"""HTTP API + static frontend."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sqlite3
import tempfile
import time
from contextlib import asynccontextmanager, contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import Body, FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import coa, config, db, domain, export_xlsx, intake, lists, mailread, platts_specs, sharing, vault
from .backup import BackupEngine
from .constants import (
    API_MAX, API_MIN, INCOTERM_INFO, SIDES, STAGES, UNITS, api_from_sg, bbl_per_mt, default_bbl_per_unit, linkage_list,
    parse_term,
)

log = logging.getLogger("tracker.api")
STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
NO_DIRTY_PREFIXES = ("/api/backup", "/api/export", "/api/heartbeat", "/api/settings",
                     "/api/documents/auto-match", "/api/session", "/api/host/")
WRITE_METHODS = ("POST", "PUT", "PATCH", "DELETE")

engine = BackupEngine(exporter=lambda: export_xlsx.write_snapshot())
feed = sharing.ChangeFeed()
sign_in_guard = sharing.SignInGuard()


def today() -> date:
    override = os.environ.get("FOT_TODAY")
    return date.fromisoformat(override) if override else date.today()


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = config.load_settings()
    db.set_active_path(settings["db_path"])
    with db.session() as conn:
        db.init_db(conn)
    app.state.last_heartbeat = time.monotonic()
    if not os.environ.get("FOT_NO_AUTO_BACKUP"):
        engine.start()
    yield
    engine.shutdown()


# No interactive API pages: once the tracker is shared they would be open to anyone on the network.
app = FastAPI(title="HELM", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
# The launcher sets these for a real run; on their own they describe a tracker only this PC can reach.
app.state.hosting = False
app.state.port = None
app.state.share_error = None
app.state.stop_requested = False


def on_network() -> bool:
    """True when the launcher started this run reachable from other PCs (sharing was on at start-up)."""
    return bool(getattr(app.state, "hosting", False))


def _host_only(path: str) -> bool:
    """Things that act on the host PC itself: its settings, its backups, opening/copying files on its screen."""
    return (path == "/api/settings"
            or path.startswith(("/api/backup/restore", "/api/backup/snapshots", "/api/host/", "/api/tanks/",
                                "/api/lists/"))
            or path == "/api/export/open" or path.endswith(("/open", "/reveal", "/copy")))


def _change_kind(method: str, path: str) -> str:
    if path == "/api/movements" or path.endswith("/duplicate"):
        return "create"
    if method == "DELETE" and path.startswith("/api/movements/"):
        return "delete"
    if path.startswith(("/api/tanks/", "/api/lists/")):
        return "tanks"  # other windows reload the tanks and the drop-down lists as well as the schedule
    return "update"


def _refuse(status: int, detail: str, **extra) -> JSONResponse:
    return JSONResponse(status_code=status, content={"detail": detail, **extra})


@app.middleware("http")
async def gatekeeper(request: Request, call_next):
    """Works out who is asking, keeps other PCs out until they have signed in, and records what changed."""
    path = request.url.path
    is_api = path.startswith("/api/")
    peer = request.client.host if request.client else ""
    who = sharing.Caller(is_host=not on_network() or peer in sharing.LOOPBACK,
                         client=request.headers.get("x-fot-client", "")[:40])
    if is_api:
        settings = config.load_settings()
        if who.is_host:
            who.name = settings["host_user_name"] or None
        elif not settings["host_enabled"]:
            if path != "/api/session":
                return _refuse(403, "Sharing is switched off on the host PC")
        else:
            who.name = sharing.read_token(request.cookies.get(sharing.COOKIE), settings)
            if path != "/api/session":
                if who.name is None:
                    return _refuse(401, "Sign in with the HELM passcode", sign_in=True)
                if _host_only(path):
                    return _refuse(403, "That can only be done on the host PC")
        # A web page somewhere else must not be able to post to the tracker through this browser.
        origin = request.headers.get("origin")
        if (request.method in WRITE_METHODS and origin
                and urlsplit(origin).netloc.lower() != (request.headers.get("host") or "").lower()):
            return _refuse(403, "Request refused: it did not come from the HELM window")

    token = sharing.enter(who)
    try:
        response = await call_next(request)
    finally:
        sharing.leave(token)

    if is_api and request.method in WRITE_METHODS and response.status_code < 400:
        if not path.startswith(NO_DIRTY_PREFIXES) and not path.endswith(("/open", "/reveal", "/copy")):
            engine.mark_dirty()
            feed.add(who, _change_kind(request.method, path), who.touched)
        elif path == "/api/backup/restore":
            feed.add(who, "restore")
        elif path == "/api/settings":
            feed.add(who, "settings")
    if path == "/" or path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache"
    return response


class EditConflict(Exception):
    """Somebody else changed the same field after this window last loaded it."""

    def __init__(self, info: dict):
        super().__init__(info["label"])
        self.info = info


@app.exception_handler(EditConflict)
async def edit_conflict_handler(request: Request, exc: EditConflict):
    who = exc.info.get("by") or "Someone else"
    return JSONResponse(status_code=409, content={
        "detail": f"{who} changed {exc.info['label']} while you had this open", "conflict": exc.info})


@app.exception_handler(ValueError)
async def value_error_handler(request: Request, exc: ValueError):
    return JSONResponse(status_code=400, content={"detail": str(exc)})


@app.exception_handler(sqlite3.IntegrityError)
async def integrity_error_handler(request: Request, exc: sqlite3.IntegrityError):
    return JSONResponse(status_code=409, content={"detail": f"Database constraint: {exc}"})


# --------------------------------------------------------------------------- validation

def _enum(values, nullable=True):
    """One of a fixed list of values, or (given a name) of a list the desk can add to in Settings."""
    return ("enum", values, nullable)


FIELDS = {
    "movements": {
        "move_date": ("date", None, False),
        "window_start": ("date", None, True),
        "window_end": ("date", None, True),
        "stage": _enum(STAGES, False),
        "is_potential": ("bool", None, False),
        "movement_type": _enum("movement_types", False),
        "location": _enum("locations", False),
        "description": ("text", None, True),
        "transport": ("text", None, True),
        "t4_number": ("upper", None, True),
        "linkage": ("linkages", None, True),
        "inspector": _enum("inspectors"),
        "notes": ("text", None, True),
        "sort_order": ("int", None, False),
    },
    "deal_legs": {
        "side": _enum(SIDES, False),
        "trade_number": ("upper", None, True),
        "counterparty": ("text", None, True),
        "grade": _enum("grades"),
        "incoterm": _enum("incoterms"),
        "contract_qty": ("float", None, True),
        "contract_unit": _enum(UNITS, False),
        "est_bbl_per_unit": ("float", None, True),
        "is_platts_window": ("bool", None, False),
        "platts_spec": _enum(platts_specs.PLATTS_SPEC_CODES),
        "term_stem": ("upper", None, True),
        "term_lifting_no": ("int", None, True),
        "notes": ("text", None, True),
        "api_gravity": ("float", None, True),
        "api_slider": ("bool", None, False),
        "visc_slider": ("bool", None, False),
        "flash_slider": ("bool", None, False),
        "term_month": ("month", None, True),
    },
    "tank_legs": {
        "tank_id": ("text", None, False),
        "planned_bbl": ("float", None, True),
        "bol_bbl": ("float", None, True),
        "actual_bbl": ("float", None, True),
        "measured_sg": ("float", None, True),
        "notes": ("text", None, True),
    },
    "documents": {
        "movement_id": ("int", None, True),
        "doc_type": _enum("doc_types", False),
        "notes": ("text", None, True),
    },
    "delivery_units": {
        "movement_id": ("int", None, False),
        "unit_type": _enum(("VESSEL", "BARGE"), False),
        "name": ("text", None, False),
        "volume_bbl": ("float", None, True),
        "sample_date": ("date", None, True),
        "lab": ("text", None, True),
        "document_id": ("int", None, True),
        "notes": ("text", None, True),
        "sort_order": ("int", None, False),
    },
}


def clean(table: str, data: dict, required=()) -> dict:
    spec = FIELDS[table]
    out = {}
    for key, value in data.items():
        if key not in spec:
            raise HTTPException(422, f"Unknown field '{key}'")
        kind, values, nullable = spec[key]
        if isinstance(value, str):
            value = value.strip()
            if value == "":
                value = None
        if value is None:
            if not nullable:
                raise HTTPException(422, f"'{key}' is required")
            out[key] = None
            continue
        try:
            if kind == "date":
                value = date.fromisoformat(str(value)[:10]).isoformat()
            elif kind == "month":
                m_str = str(value)
                if len(m_str) != 7 or m_str[4] != "-":
                    raise ValueError
                date.fromisoformat(f"{m_str}-01")
                value = m_str
            elif kind == "float":
                value = float(str(value).replace(",", ""))
            elif kind == "int":
                value = int(value)
            elif kind == "bool":
                value = 1 if value in (True, 1, "1", "true", "True", "yes") else 0
            elif kind == "upper":
                value = str(value).upper()
            elif kind == "linkages":  # as many numbers as the movement needs, kept as "A / B / C"
                value = " / ".join(linkage_list(value)) or None
            elif kind == "enum":
                value = str(value) if values is STAGES or values in lists.KEEPS_CASE else str(value).upper()
                if not (lists.allowed(values, value) if isinstance(values, str) else value in values):
                    raise ValueError
            else:
                value = str(value)
        except (TypeError, ValueError):
            raise HTTPException(422, f"Invalid value for '{key}': {data[key]!r}") from None
        out[key] = value
    for key in required:
        if out.get(key) is None:
            raise HTTPException(422, f"'{key}' is required")
    return out


def _update(conn, table: str, row_id: int, values: dict) -> None:
    if not values:
        return
    cols = ", ".join(f"{k} = ?" for k in values)
    cur = conn.execute(f"UPDATE {table} SET {cols} WHERE id = ?", (*values.values(), row_id))
    if cur.rowcount == 0:
        raise HTTPException(404, f"{table} {row_id} not found")


def _insert(conn, table: str, values: dict) -> int:
    cols = ", ".join(values)
    marks = ", ".join("?" for _ in values)
    return conn.execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})", tuple(values.values())).lastrowid


def _stamp() -> dict:
    """When, and by whom when the tracker knows (the name set for sharing, or the other PC's sign-in)."""
    return {"updated_at": datetime.now().isoformat(timespec="seconds"), "updated_by": sharing.caller().name}


def _touch(conn, movement_id: int) -> None:
    stamp = _stamp()
    conn.execute("UPDATE movements SET updated_at = ?, updated_by = ? WHERE id = ?",
                 (stamp["updated_at"], stamp["updated_by"], movement_id))
    sharing.caller().touched.add(movement_id)


@contextmanager
def _writing(conn):
    """One write at a time: the write lock is taken before anything is read, so two people saving at the
    same moment cannot both act on the same 'before' picture (same next move code, same old value)."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.rollback()
        raise
    else:
        conn.commit()


FIELD_LABELS = {
    "move_date": "the date", "window_start": "the laycan start", "window_end": "the laycan end", "stage": "the stage",
    "is_potential": "the potential flag", "movement_type": "the type", "location": "the location",
    "description": "the description", "transport": "the transport", "t4_number": "the T4 #", "linkage": "the linkage",
    "inspector": "the inspector", "notes": "the notes", "side": "the side", "trade_number": "the trade #",
    "counterparty": "the counterparty", "grade": "the grade", "incoterm": "the incoterm",
    "contract_qty": "the quantity", "contract_unit": "the unit", "est_bbl_per_unit": "the bbl per unit",
    "is_platts_window": "the Platts window flag", "platts_spec": "the Platts specification",
    "term_stem": "the term contract #",
    "term_lifting_no": "the lifting #", "tank_id": "the tank", "planned_bbl": "the planned volume",
    "bol_bbl": "the BOL volume", "actual_bbl": "the actual volume", "measured_sg": "the SG",
    "api_gravity": "the API gravity", "api_slider": "the API slider box", "visc_slider": "the viscosity slider box",
    "flash_slider": "the flash slider box",
    "term_month": "the quota month", "unit_type": "the carrier type", "name": "the vessel / barge name",
    "volume_bbl": "the parcel volume", "sample_date": "the sample date", "lab": "the lab",
    "document_id": "the linked certificate",
}


def _same(a, b) -> bool:
    def norm(v):
        if isinstance(v, str):
            v = v.strip()
        if v == "":
            return None
        return float(v) if isinstance(v, (int, float)) else v
    a, b = norm(a), norm(b)
    if isinstance(a, float) and isinstance(b, float):
        return abs(a - b) < 1e-9
    return a == b


def _guard(table: str, row, values: dict, was, movement) -> None:
    """Refuse to overwrite a field that somebody else changed since this window last loaded it.

    `was` is what the window believed each field held before the edit. If the stored value is neither that
    nor the value being saved, the other person got there first and the user is asked which one to keep."""
    if not isinstance(was, dict):
        return
    for name, new in values.items():
        if name not in was or name not in FIELDS[table]:
            continue
        try:
            before = clean(table, {name: was[name]})[name]
        except HTTPException:
            continue
        now = row[name]
        if _same(now, before) or _same(now, new):
            continue
        by = movement["updated_by"]
        raise EditConflict({
            "field": name, "label": FIELD_LABELS.get(name, name), "current": now, "yours": new,
            # The last person to touch the movement; if that is the asker, it was another window of theirs.
            "by": by if by != sharing.caller().name else None, "at": movement["updated_at"],
        })


def _movement_or_404(conn, movement_id: int) -> dict:
    row = conn.execute("SELECT * FROM movements WHERE id = ?", (movement_id,)).fetchone()
    if not row:
        raise HTTPException(404, f"Movement {movement_id} not found")
    return dict(row)


def _check_tank(conn, tank_id):
    if tank_id is not None and not conn.execute("SELECT 1 FROM tanks WHERE id = ?", (tank_id,)).fetchone():
        raise HTTPException(422, f"Unknown tank '{tank_id}'")


# --------------------------------------------------------------------------- meta & board

@app.get("/api/health")
def health():
    return {"ok": True, "db": str(db.active_path())} if sharing.caller().is_host else {"ok": True}


@app.post("/api/heartbeat")
def heartbeat(request: Request):
    request.app.state.last_heartbeat = time.monotonic()
    return {"ok": True}


# --------------------------------------------------------------------------- sharing with a second PC

def _session(who: sharing.Caller, settings: dict) -> dict:
    return {
        "sharing": on_network() and bool(settings["host_enabled"]),
        "is_host": who.is_host,
        "signed_in": who.is_host or who.name is not None,
        "name": who.name,
        "host_pc": sharing.host_name(),
        "host_user": settings["host_user_name"] or None,
        "share_error": getattr(app.state, "share_error", None) if who.is_host else None,
    }


@app.get("/api/session")
def session_info():
    return _session(sharing.caller(), config.load_settings())


@app.post("/api/session")
def sign_in(request: Request, response: Response, payload: dict = Body(...)):
    who = sharing.caller()
    settings = config.load_settings()
    if who.is_host:
        return _session(who, settings)
    if not settings["host_enabled"]:
        raise HTTPException(403, "Sharing is switched off on the host PC")
    peer = request.client.host if request.client else ""
    if sign_in_guard.locked(peer):
        raise HTTPException(429, "Too many wrong passcodes. Wait a few minutes and try again.")
    name = " ".join(str(payload.get("name") or "").split())[:sharing.NAME_MAX]
    if not name:
        raise HTTPException(422, "Enter your name")
    if not sharing.verify_passcode(str(payload.get("passcode") or ""), settings["host_passcode_hash"]):
        sign_in_guard.failed(peer)
        log.warning("Wrong tracker passcode from %s", peer)
        raise HTTPException(401, "Wrong passcode")
    sign_in_guard.passed(peer)
    log.info("%s signed in from %s", name, peer)
    response.set_cookie(sharing.COOKIE, sharing.make_token(name, settings), max_age=sharing.SESSION_DAYS * 86400,
                        httponly=True, samesite="strict", path="/")
    who.name = name
    return _session(who, settings)


@app.delete("/api/session")
def sign_out(response: Response):
    response.delete_cookie(sharing.COOKIE, path="/")
    return {"signed_in": False}


@app.get("/api/changes")
def changes(since: int = -1, boot: str = ""):
    """What other windows changed since `since`, and who else has the tracker open. Polled every few seconds."""
    return feed.poll(since, boot, sharing.caller())


@app.post("/api/host/stop")
def host_stop(request: Request):
    """Quit the tracker on the host PC (while sharing, closing the window alone leaves it running)."""
    request.app.state.stop_requested = True
    return {"stopping": True}


@app.get("/api/meta")
def meta():
    with db.session() as conn:
        tanks = [dict(r) for r in conn.execute("SELECT * FROM tanks ORDER BY sort_order")]
        added = lists.added(conn)
    # Each list is its built-in entries followed by what the desk added in Settings.
    merged = {name: list(spec[1]) + added[name] for name, spec in lists.LISTS.items()}
    return {
        "today": today().isoformat(),
        "stages": STAGES, "sides": SIDES, "units": UNITS, **merged, "added": added, "tanks": tanks,
        "incoterm_info": INCOTERM_INFO,
        "platts_specs": platts_specs.PLATTS_PROFILE_META,
        "default_bbl_per_unit": {
            u: {g: default_bbl_per_unit(u, g) for g in merged["grades"]} for u in UNITS
        },
    }


@app.post("/api/lists/{name}")
def add_list_entry(name: str, payload: dict = Body(...)):
    """Add an entry to a drop-down list (a location, an inspection company, ...). Done from Settings on the host PC."""
    try:
        with db.session() as conn:
            with _writing(conn):
                value = lists.add(conn, name, payload.get("value"))
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from None
    return {"list": name, "value": value}


@app.post("/api/lists/{name}/remove")
def remove_list_entry(name: str, payload: dict = Body(...)):
    """Take an added entry off a list. Refused while a movement, deal leg or document still uses it."""
    try:
        with db.session() as conn:
            with _writing(conn):
                lists.remove(conn, name, payload.get("value"))
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from None
    return {"list": name, "removed": payload.get("value")}


TANK_GRADES = ("LSFO", "HSFO")
TANK_NUMBERS = {  # field: (label, may be left blank)
    "gross_safe_fill": ("gross safe fill", False), "net_safe_fill": ("net safe fill", False),
    "min_circ": ("min circulation", False), "rate_in": ("rate in", True), "rate_out": ("rate out", True),
    "rate_strip": ("strip rate", True),
}


@app.put("/api/tanks/{tank_id}")
def update_tank(tank_id: str, payload: dict = Body(...)):
    """Change what a tank holds (LSFO / HSFO) or its limits and rates. Done from Settings on the host PC."""
    values = {}
    if "grade" in payload:
        if payload["grade"] not in TANK_GRADES:
            raise HTTPException(422, f"A tank holds {' or '.join(TANK_GRADES)}")
        values["grade"] = payload["grade"]
    for name, (label, blank_ok) in TANK_NUMBERS.items():
        if name not in payload:
            continue
        raw = payload[name]
        if raw in (None, ""):
            if not blank_ok:
                raise HTTPException(422, f"Tank {tank_id}: enter the {label}")
            values[name] = None
            continue
        try:
            number = float(raw)
        except (TypeError, ValueError):
            raise HTTPException(422, f"Tank {tank_id}: the {label} is not a number") from None
        if isinstance(raw, bool) or number != number or number < 0 or (number == 0 and name != "min_circ"):
            raise HTTPException(422, f"Tank {tank_id}: the {label} must be more than zero")
        values[name] = number
    unknown = set(payload) - set(values)
    if unknown:
        raise HTTPException(422, f"Unknown tank field: {', '.join(sorted(unknown))}")
    with db.session() as conn:
        with _writing(conn):
            row = conn.execute("SELECT * FROM tanks WHERE id = ?", (tank_id,)).fetchone()
            if not row:
                raise HTTPException(404, f"Tank {tank_id} not found")
            merged = {**dict(row), **values}
            if merged["net_safe_fill"] > merged["gross_safe_fill"]:
                raise HTTPException(422, f"Tank {tank_id}: net safe fill cannot be more than gross safe fill")
            if merged["min_circ"] >= merged["gross_safe_fill"]:
                raise HTTPException(422, f"Tank {tank_id}: min circulation must be below gross safe fill")
            if values:
                _update(conn, "tanks", tank_id, values)
        return dict(conn.execute("SELECT * FROM tanks WHERE id = ?", (tank_id,)).fetchone())


@app.get("/api/board")
def board():
    t = today()
    with db.session() as conn:
        ds = domain.load(conn)
    warnings, proj = domain.analyze(ds, t, config.load_settings())
    # End-of-day tank balances for every day shown on the board (the Excel T:Y running balance).
    eod = {}
    for iso in sorted({m["move_date"] for m in ds.movements.values()} | {t.isoformat()}):
        day = domain.parse_date(iso)
        if day < proj.start:
            continue
        eod[iso] = {
            tid: {"bbl": proj.balance(day, tid),
                  "state": domain.limit_state(ds.tank_by_id[tid], proj.balance(day, tid))}
            for tid in proj.tank_ids
        }
    cur_terms = domain.term_summary(ds, t.isoformat()[:7], include_archived=False)
    counterparties = sorted({
        *(r["counterparty"].strip() for r in ds.terms.values() if r.get("counterparty") and r["counterparty"].strip()),
        *(d["counterparty"].strip() for dl in ds.deals.values() for d in dl if d.get("counterparty") and d["counterparty"].strip()),
    }, key=str.lower)
    unit_names = sorted({
        *(u["name"].strip() for ul in ds.units.values() for u in ul if u.get("name") and u["name"].strip()),
        *(
            n
            for m in ds.movements.values()
            if m["movement_type"] in ("VESSEL", "BARGE") and m.get("transport")
            for n in coa.split_transport_names(m["transport"])
        ),
    }, key=str.lower)
    return {
        "today": t.isoformat(),
        "movements": [domain.movement_summary(ds, m, warnings.get(m["id"], [])) for m in ds.movements.values()],
        "tanks": domain.tank_strip(ds, proj, t),
        "eod": eod,
        "unassigned_docs": len(ds.unassigned_docs),
        "counterparties": counterparties,
        "unit_names": unit_names,
        "term_stems": sorted({
            *(s for s, row in ds.terms.items() if not row.get("archived")),
            *(d["term_stem"] for dl in ds.deals.values() for d in dl if d.get("term_stem")),
        }),
        "term_choices": [
            {
                "term_stem": tc["term_stem"],
                "has_deal_stem": tc["has_deal_stem"],
                "display_stem": tc["display_stem"],
                "title": tc["title"],
                "side": tc["side"],
                "counterparty": tc["counterparty"],
                "grade": tc["grade"],
                "incoterm": tc["incoterm"],
                "monthly_qty": tc["monthly_qty"],
                "monthly_unit": tc["monthly_unit"],
                "period_status": tc["period_status"],
                "start_month": tc["start_month"],
                "end_month": tc["end_month"],
                "next_lifting_no": tc["next_lifting_no"],
                "next_trade_number": tc["next_trade_number"],
            }
            for tc in cur_terms
        ],
    }


def _coa_api(conn, tank_ids) -> list[dict]:
    """The API gravity on each tank's latest certificate, offered when a metric-ton leg is given its API.
    A certificate that gives a specific gravity but no API has it worked out from that."""
    def number(value):
        try:
            return float(str(value).lstrip("<>").replace(",", ""))
        except ValueError:
            return None

    out = []
    for tank_id in tank_ids:
        row = conn.execute("SELECT sample_date, specs FROM coas WHERE tank_id = ? "
                           "ORDER BY sample_date DESC, id DESC LIMIT 1", (tank_id,)).fetchone()
        if not row:
            continue
        specs = {s.get("key"): s.get("value") for s in json.loads(row["specs"] or "[]")}
        api, source = number(specs.get("api")), "API"
        if api is None:
            sg = number(specs.get("sg"))
            if sg and 0.6 < sg < 1.3:
                api, source = api_from_sg(sg), "SG"
        if api is not None and API_MIN <= api <= API_MAX:
            out.append({"tank_id": tank_id, "api": round(api, 1), "sample_date": row["sample_date"], "from": source})
    return out


def _unit_detail_view(u: dict, docs_by_id: dict[int, dict]) -> dict:
    specs = json.loads(u.get("specs") or "[]") if isinstance(u.get("specs"), str) else list(u.get("specs") or [])
    api_val, sg_val, api_src = coa.api_and_sg(specs)
    mb = coa.metals_breakdown(specs)
    by_key = {s.get("key"): s.get("value") for s in specs if isinstance(s, dict)}
    visc_val = None
    visc_key = None
    for vk in ("visc50", "visc100", "visc40", "visc"):
        num = coa.spec_number(by_key.get(vk))
        if num is not None:
            visc_val = num
            visc_key = vk
            break
    doc = docs_by_id.get(u.get("document_id")) if u.get("document_id") else None
    return {
        **u,
        "specs": specs,
        "filename": doc["filename"] if doc else None,
        "doc_type": doc["doc_type"] if doc else None,
        "api": round(api_val, 2) if api_val is not None else None,
        "sg": round(sg_val, 4) if sg_val is not None else None,
        "api_source": api_src,
        "visc": visc_val,
        "visc_key": visc_key,
        "alsi_effective": mb["alsi_effective"],
        "metals_total": mb["metals_total"],
    }


def movement_detail(conn, movement_id: int) -> dict:
    _movement_or_404(conn, movement_id)
    t = today()
    ds = domain.load(conn)
    warnings, proj = domain.analyze(ds, t, config.load_settings())
    m = ds.movements[movement_id]
    out = domain.movement_summary(ds, m, warnings.get(movement_id, []))
    out["documents"] = ds.docs.get(movement_id, [])
    docs_by_id = {
        d["id"]: d
        for d in [*(x for dl in ds.docs.values() for x in dl), *ds.unassigned_docs]
    }
    units = [_unit_detail_view(u, docs_by_id) for u in ds.units.get(movement_id, [])]
    out["delivery_units"] = units
    out["unit_composite"] = coa.composite_summary(units) if len(units) >= 2 else None

    unit_offers = []
    for u in units:
        if u["api"] is not None and API_MIN <= u["api"] <= API_MAX:
            unit_offers.append({
                "unit_id": u["id"],
                "unit_type": u["unit_type"],
                "name": u["name"],
                "label": u["name"],
                "api": round(u["api"], 1),
                "sample_date": u.get("sample_date") or m["move_date"],
                "from": u["api_source"] or "API",
            })
    if len(unit_offers) >= 2 and out["unit_composite"] and out["unit_composite"].get("api") is not None:
        comp_api = out["unit_composite"]["api"]
        if API_MIN <= comp_api <= API_MAX:
            unit_offers.append({
                "unit_id": None,
                "unit_type": "COMPOSITE",
                "name": "Composite",
                "label": f"Composite ({len(unit_offers)})",
                "api": round(comp_api, 1),
                "sample_date": m["move_date"],
                "from": "weighted SG",
            })
    out["unit_coa_api"] = unit_offers

    existing_unit_names = {u["name"].strip().upper() for u in units if u.get("name")}
    out["transport_unit_candidates"] = [
        n for n in coa.split_transport_names(m.get("transport"))
        if n.upper() not in existing_unit_names
    ]

    out["checklist"] = domain.stage_checklist(ds, m)
    out["stage_gaps"] = domain.stage_gaps(ds, m)
    out["reminders"] = domain.incoterm_reminders(ds, m)
    out["position"] = domain.deal_position(ds, movement_id)
    out["provisional"] = domain.suggest_provisional_leg(ds, m, proj)
    out["platts_check"] = ds.platts_checks.get(movement_id)
    out["coa_api"] = _coa_api(conn, list(dict.fromkeys(leg["tank_id"] for leg in ds.legs.get(movement_id, []))))
    day = domain.parse_date(m["move_date"])
    out["tank_context"] = {
        leg["tank_id"]: {
            "eod_bbl": proj.balance(day, leg["tank_id"]),
            "state": domain.limit_state(ds.tank_by_id[leg["tank_id"]], proj.balance(day, leg["tank_id"])),
        }
        for leg in ds.legs.get(movement_id, [])
    }
    return out


# --------------------------------------------------------------------------- movements

@app.get("/api/movements/{movement_id}")
def get_movement(movement_id: int):
    with db.session() as conn:
        return movement_detail(conn, movement_id)


@app.post("/api/movements")
def create_movement(payload: dict = Body(...)):
    payload = dict(payload)
    payload.setdefault("stage", "Booked")
    payload.setdefault("location", "BOSTCO")
    values = clean("movements", payload, required=("move_date", "movement_type", "location"))
    with db.session() as conn:
        with _writing(conn):
            values["move_code"] = domain.next_move_code(conn, values["move_date"])
            values["updated_by"] = sharing.caller().name
            values.setdefault("sort_order", _end_of_day(conn, values["move_date"]))
            mid = _insert(conn, "movements", values)
            sharing.caller().touched.add(mid)
        return movement_detail(conn, mid)


def _end_of_day(conn, day: str) -> int:
    """The place after the last movement of a day: where a new row, or one moved in from another day, goes."""
    return conn.execute("SELECT COALESCE(MAX(sort_order), 0) + 1 FROM movements WHERE move_date = ?", (day,)).fetchone()[0]


@app.post("/api/movements/order")
def order_movements(payload: dict = Body(...)):
    """The movements of one day dragged into a new order, to show the order the operations happen in.
    `order` may hold only some of the day's movements (the board can be filtered): those take the places they
    had between them, in the new order, and the day's other movements stay where they are."""
    try:
        day = date.fromisoformat(str(payload.get("date"))[:10]).isoformat()
        order = [int(x) for x in payload.get("order") or []]
    except (TypeError, ValueError):
        raise HTTPException(422, "'date' and 'order', a list of movement ids, are required") from None
    with db.session() as conn:
        with _writing(conn):
            current = [r["id"] for r in conn.execute(
                "SELECT id FROM movements WHERE move_date = ? ORDER BY sort_order, id", (day,))]
            given = set(order)
            if not order or len(given) != len(order) or not given <= set(current):
                raise HTTPException(409, "The movements on this day have changed. Look again, then reorder.")
            moved = iter(order)
            new = [next(moved) if mid in given else mid for mid in current]
            for position, mid in enumerate(new, start=1):
                conn.execute("UPDATE movements SET sort_order = ? WHERE id = ?", (position, mid))
    return {"date": day, "order": new}


@app.put("/api/movements/{movement_id}")
def update_movement(movement_id: int, payload: dict = Body(...)):
    payload = dict(payload)
    was = payload.pop("_was", None)
    values = clean("movements", payload)
    with db.session() as conn:
        with _writing(conn):
            row = _movement_or_404(conn, movement_id)
            _guard("movements", row, values, was, row)
            if values.get("move_date", row["move_date"]) != row["move_date"] and "sort_order" not in values:
                values["sort_order"] = _end_of_day(conn, values["move_date"])  # moved to another day: after that day's rows
            values.update(_stamp())
            _update(conn, "movements", movement_id, values)
            sharing.caller().touched.add(movement_id)
        return movement_detail(conn, movement_id)


@app.delete("/api/movements/{movement_id}")
def delete_movement(movement_id: int):
    with db.session() as conn:
        _movement_or_404(conn, movement_id)
        docs = [dict(r) for r in conn.execute("SELECT * FROM documents WHERE movement_id = ?", (movement_id,))]
        # A certificate filed on the COAs tab stays a tank's certificate: it goes with the tank's others, not to Unassigned.
        filed = {r["document_id"]: r["tank_id"] for r in conn.execute("SELECT document_id, tank_id FROM coas")}
        with conn:
            for d in docs:
                folder = _coa_folder(filed[d["id"]]) if d["id"] in filed else vault.folder_for(None)
                new_rel = vault.relocate(d["rel_path"], folder)
                conn.execute("UPDATE documents SET movement_id = NULL, rel_path = ? WHERE id = ?", (new_rel, d["id"]))
            conn.execute("DELETE FROM movements WHERE id = ?", (movement_id,))
        sharing.caller().touched.add(movement_id)
    return {"deleted": movement_id, "documents_unassigned": sum(1 for d in docs if d["id"] not in filed)}


@app.post("/api/movements/{movement_id}/duplicate")
def duplicate_movement(movement_id: int):
    with db.session() as conn:
        with _writing(conn):
            src = _movement_or_404(conn, movement_id)
            copy = {k: src[k] for k in ("move_date", "window_start", "window_end", "is_potential", "movement_type",
                                        "location", "description", "transport", "inspector", "notes")}
            copy["stage"] = "Booked"
            copy["sort_order"] = _end_of_day(conn, src["move_date"])
            copy["move_code"] = domain.next_move_code(conn, src["move_date"])
            copy["updated_by"] = sharing.caller().name
            new_id = _insert(conn, "movements", copy)
            sharing.caller().touched.add(new_id)
            for d in conn.execute("SELECT * FROM deal_legs WHERE movement_id = ?", (movement_id,)).fetchall():
                row = {k: d[k] for k in d.keys()
                       if k not in ("id", "movement_id", "trade_number", "term_lifting_no", "term_month")}
                row["movement_id"] = new_id
                _insert(conn, "deal_legs", row)
            for t in conn.execute("SELECT * FROM tank_legs WHERE movement_id = ?", (movement_id,)).fetchall():
                _insert(conn, "tank_legs", {"movement_id": new_id, "tank_id": t["tank_id"],
                                            "planned_bbl": domain.effective_bbl(dict(t))})
        return movement_detail(conn, new_id)


# --------------------------------------------------------------------------- deal legs

def _deal_defaults(values: dict, existing: dict | None, payload: dict) -> dict:
    merged = {**(existing or {}), **values}
    typed = values.get("est_bbl_per_unit")  # before a default is filled in below
    if "trade_number" in values and "term_stem" not in payload:
        stem, lifting = parse_term(values["trade_number"])
        # Keep a manually linked term_stem when a spot-shaped trade number is edited; only replace or clear
        # when the new trade # carries a .NNN suffix or the old stem came from the old .NNN trade #.
        if stem is not None or existing is None or parse_term(existing.get("trade_number"))[0] == existing.get("term_stem"):
            values["term_stem"] = stem
            if "term_lifting_no" not in payload:
                values["term_lifting_no"] = lifting
    if existing is None and values.get("est_bbl_per_unit") is None:
        values["est_bbl_per_unit"] = default_bbl_per_unit(merged.get("contract_unit") or "BBL", merged.get("grade"))
    elif existing is not None and ("contract_unit" in values or "grade" in values) and "est_bbl_per_unit" not in payload:
        old_default = default_bbl_per_unit(existing.get("contract_unit"), existing.get("grade"))
        # a figure for the old unit means nothing for a new one; a figure typed in by hand survives a change of grade
        if merged.get("contract_unit") != existing.get("contract_unit") or existing.get("est_bbl_per_unit") in (None, old_default):
            values["est_bbl_per_unit"] = default_bbl_per_unit(merged.get("contract_unit"), merged.get("grade"))
    return _deal_api(values, existing, typed)


def _deal_api(values: dict, existing: dict | None, typed) -> dict:
    """A metric-ton leg given an API takes its bbl per metric ton from the API table instead of the default.
    `typed` is the bbl per unit this request itself gave, if it gave one."""
    merged = {**(existing or {}), **values}
    api = merged.get("api_gravity")
    if "api_gravity" in values and api is not None and not API_MIN <= api <= API_MAX:
        raise HTTPException(422, f"The API gravity is between {API_MIN:g} and {API_MAX:g}")
    if merged.get("contract_unit") != "MT":
        if api is not None:
            values["api_gravity"] = None  # an API only converts metric tons
    elif typed is not None:
        if api is not None and "api_gravity" not in values:
            values["api_gravity"] = None  # a figure typed by hand is no longer the table's
    elif api is not None:
        if existing is None or {"api_gravity", "contract_unit", "grade", "est_bbl_per_unit"} & set(values):
            values["est_bbl_per_unit"] = bbl_per_mt(api)
    elif "api_gravity" in values and existing is not None and existing.get("api_gravity") is not None:
        values["est_bbl_per_unit"] = default_bbl_per_unit("MT", merged.get("grade"))  # the API was cleared
    return values


@app.post("/api/movements/{movement_id}/deals")
def create_deal(movement_id: int, payload: dict = Body(...)):
    payload = dict(payload)
    payload.setdefault("side", "BUY")
    payload.setdefault("contract_unit", "KB")
    values = clean("deal_legs", payload, required=("side",))
    with db.session() as conn:
        with conn:
            _movement_or_404(conn, movement_id)
            values = _deal_defaults(values, None, payload)
            values["movement_id"] = movement_id
            _insert(conn, "deal_legs", values)
            _touch(conn, movement_id)
        return movement_detail(conn, movement_id)


@app.put("/api/deals/{deal_id}")
def update_deal(deal_id: int, payload: dict = Body(...)):
    payload = dict(payload)
    was = payload.pop("_was", None)
    adjust_tank = bool(payload.pop("adjust_planned_tank", False))
    values = clean("deal_legs", payload)
    with db.session() as conn:
        with _writing(conn):
            row = conn.execute("SELECT * FROM deal_legs WHERE id = ?", (deal_id,)).fetchone()
            if not row:
                raise HTTPException(404, f"Deal leg {deal_id} not found")
            existing = dict(row)
            _guard("deal_legs", row, values, was, _movement_or_404(conn, row["movement_id"]))
            # If this leg sits on an auto-stemmed (Counterparty+Grade) contract and is now given its first .NNN trade #,
            # promote the contract's stem to that real deal stem automatically.
            cur_stem = existing.get("term_stem")
            if domain.is_auto_stem(cur_stem) and "trade_number" in values and values["trade_number"]:
                p_stem, p_lift = parse_term(values["trade_number"])
                if p_stem and not _term_exists(conn, p_stem):
                    _rename_term_stem(conn, cur_stem, p_stem)
                    existing["term_stem"] = p_stem
                    values["term_stem"] = p_stem
                    payload["term_stem"] = p_stem
                    if "term_lifting_no" not in payload and existing.get("term_lifting_no") is None and p_lift is not None:
                        values["term_lifting_no"] = p_lift
                        payload["term_lifting_no"] = p_lift
            values = _deal_defaults(values, existing, payload)
            old_bbl = domain.deal_bbl(existing)
            new_bbl = domain.deal_bbl({**existing, **values})
            _update(conn, "deal_legs", deal_id, values)
            if adjust_tank and old_bbl is not None and new_bbl is not None:
                _adjust_single_planned_tank(conn, row["movement_id"], {**existing, **values}["side"], new_bbl - old_bbl)
            _touch(conn, row["movement_id"])
        return movement_detail(conn, row["movement_id"])


@app.post("/api/movements/{movement_id}/deals/order")
def order_deals(movement_id: int, payload: dict = Body(...)):
    """Deal legs dragged into a new order. Dragging them back to buys-then-sells returns the movement to automatic."""
    try:
        order = [int(x) for x in payload.get("order") or []]
    except (TypeError, ValueError):
        raise HTTPException(422, "'order' must be a list of deal leg ids") from None
    with db.session() as conn:
        with _writing(conn):
            _movement_or_404(conn, movement_id)
            automatic = [r["id"] for r in conn.execute(
                f"SELECT id FROM deal_legs WHERE movement_id = ? ORDER BY {domain.DEAL_AUTO_ORDER}", (movement_id,))]
            if sorted(order) != sorted(automatic):
                raise HTTPException(409, "The deal legs on this movement have changed. Look again, then reorder.")
            for position, deal_id in enumerate(order):
                conn.execute("UPDATE deal_legs SET sort_order = ? WHERE id = ?",
                             (None if order == automatic else position, deal_id))
            _touch(conn, movement_id)
        return movement_detail(conn, movement_id)


def _append_note(existing: str | None, line: str | None) -> str | None:
    line = (line or "").strip()
    if not line:
        return existing
    base = (existing or "").rstrip()
    return f"{base}\n{line}" if base else line


@app.post("/api/deals/{deal_id}/split-term")
def split_term_deal(deal_id: int, payload: dict = Body(...)):
    """Split a movement's term deal leg into two legs on the same movement (for example finishing .007 and
    putting the balance onto .008, or counting part of a barge toward one quota month and the rest toward the next)."""
    raw_first = payload.get("first_qty")
    try:
        first_qty = float(str(raw_first).replace(",", ""))
    except (TypeError, ValueError):
        raise HTTPException(422, "Enter the quantity to keep on the first deal leg") from None
    if isinstance(raw_first, bool) or not 0 < first_qty < float("inf"):
        raise HTTPException(422, "The first leg's quantity must be more than zero")

    with db.session() as conn:
        with _writing(conn):
            row = conn.execute("SELECT * FROM deal_legs WHERE id = ?", (deal_id,)).fetchone()
            if not row:
                raise HTTPException(404, f"Deal leg {deal_id} not found")
            d = dict(row)
            m = _movement_or_404(conn, d["movement_id"])
            stem = (str(payload.get("term_stem") or d.get("term_stem") or "").strip().upper()) or None
            if not stem:
                raise HTTPException(422, "This deal leg is not linked to a term contract")
            total = d.get("contract_qty")
            if total is None or total <= 0:
                raise HTTPException(422, "Enter a total quantity on the deal leg before splitting it")
            if first_qty >= float(total) - 1e-9:
                raise HTTPException(422, f"The first leg must be less than the total ({total:g} {d['contract_unit'].lower()})")
            second_qty = round(float(total) - first_qty, 4)

            first_month = _opt_month(payload.get("first_term_month"), "first_term_month") if "first_term_month" in payload else d.get("term_month")
            if first_month == m["move_date"][:7]:
                first_month = None
            second_month = _opt_month(payload.get("second_term_month"), "second_term_month")
            if second_month == m["move_date"][:7]:
                second_month = None

            second_trade = (str(payload.get("second_trade_number") or "").strip().upper()) or None
            raw_lift = payload.get("second_lifting_no")
            if raw_lift in (None, ""):
                _, parsed_lift = parse_term(second_trade)
                second_lift = parsed_lift
            else:
                if isinstance(raw_lift, bool):
                    raise HTTPException(422, "Invalid lifting #")
                try:
                    second_lift = int(raw_lift)
                except (TypeError, ValueError):
                    raise HTTPException(422, "Invalid lifting #") from None

            note = (payload.get("note") or "").strip()
            unit_lbl = d["contract_unit"].lower()
            leg1_label = f"#{d['term_lifting_no']}" if d.get("term_lifting_no") is not None else (d.get("trade_number") or f"leg {deal_id}")
            leg2_label = f"#{second_lift}" if second_lift is not None else (second_trade or "split leg")
            note_1 = _append_note(d.get("notes"), note or f"Split: {first_qty:g} {unit_lbl} here, {second_qty:g} {unit_lbl} on {leg2_label}")
            note_2 = note or f"Split from {leg1_label} ({second_qty:g} {unit_lbl})"

            _update(conn, "deal_legs", deal_id, {
                "contract_qty": round(first_qty, 4),
                "term_stem": stem,
                "term_month": first_month,
                "notes": note_1,
            })

            sort_order = None
            if d.get("sort_order") is not None:
                sort_order = int(d["sort_order"]) + 1
                conn.execute(
                    "UPDATE deal_legs SET sort_order = sort_order + 1 WHERE movement_id = ? AND sort_order >= ?",
                    (d["movement_id"], sort_order),
                )

            _insert(conn, "deal_legs", {
                "movement_id": d["movement_id"],
                "side": d["side"],
                "trade_number": second_trade,
                "counterparty": d.get("counterparty"),
                "grade": d.get("grade"),
                "incoterm": d.get("incoterm"),
                "contract_qty": second_qty,
                "contract_unit": d["contract_unit"],
                "est_bbl_per_unit": d.get("est_bbl_per_unit"),
                "is_platts_window": d.get("is_platts_window", 0),
                "platts_spec": d.get("platts_spec"),
                "term_stem": stem,
                "term_lifting_no": second_lift,
                "notes": note_2,
                "sort_order": sort_order,
                "api_gravity": d.get("api_gravity"),
                "api_slider": d.get("api_slider", 0),
                "visc_slider": d.get("visc_slider", 0),
                "flash_slider": d.get("flash_slider", 0),
                "term_month": second_month,
            })
            _touch(conn, d["movement_id"])
        return movement_detail(conn, d["movement_id"])


@app.delete("/api/deals/{deal_id}")
def delete_deal(deal_id: int):
    with db.session() as conn:
        row = conn.execute("SELECT movement_id FROM deal_legs WHERE id = ?", (deal_id,)).fetchone()
        if not row:
            raise HTTPException(404, f"Deal leg {deal_id} not found")
        with conn:
            conn.execute("DELETE FROM deal_legs WHERE id = ?", (deal_id,))
            _touch(conn, row["movement_id"])
        return movement_detail(conn, row["movement_id"])


# --------------------------------------------------------------------------- tank legs

@app.post("/api/movements/{movement_id}/tank-legs")
def create_tank_leg(movement_id: int, payload: dict = Body(...)):
    values = clean("tank_legs", payload, required=("tank_id",))
    with db.session() as conn:
        _check_tank(conn, values["tank_id"])
        with conn:
            _movement_or_404(conn, movement_id)
            values["movement_id"] = movement_id
            _insert(conn, "tank_legs", values)
            _touch(conn, movement_id)
        return movement_detail(conn, movement_id)


@app.post("/api/movements/{movement_id}/provisional-leg")
def create_provisional_leg(movement_id: int, payload: dict = Body(default={})):
    with db.session() as conn:
        _movement_or_404(conn, movement_id)
        ds = domain.load(conn)
        proj = domain.project(ds, domain.horizon(ds, today()))
        suggestion = domain.suggest_provisional_leg(ds, ds.movements[movement_id], proj)
        if not suggestion:
            raise HTTPException(422, "Deal legs need a quantity (and must not net to zero) to estimate barrels")
        tank_id = payload.get("tank_id") or suggestion["tank_id"]
        _check_tank(conn, tank_id)
        with conn:
            _insert(conn, "tank_legs", {"movement_id": movement_id, "tank_id": tank_id,
                                        "planned_bbl": suggestion["planned_bbl"],
                                        "notes": "Provisional from deal legs"})
            m = ds.movements[movement_id]
            if m["stage"] == "Booked":
                conn.execute("UPDATE movements SET stage = 'Planned' WHERE id = ?", (movement_id,))
            _touch(conn, movement_id)
        return movement_detail(conn, movement_id)


@app.put("/api/tank-legs/{leg_id}")
def update_tank_leg(leg_id: int, payload: dict = Body(...)):
    payload = dict(payload)
    was = payload.pop("_was", None)
    values = clean("tank_legs", payload)
    with db.session() as conn:
        if "tank_id" in values:
            _check_tank(conn, values["tank_id"])
        with _writing(conn):
            row = conn.execute("SELECT * FROM tank_legs WHERE id = ?", (leg_id,)).fetchone()
            if not row:
                raise HTTPException(404, f"Tank leg {leg_id} not found")
            _guard("tank_legs", row, values, was, _movement_or_404(conn, row["movement_id"]))
            _update(conn, "tank_legs", leg_id, values)
            _touch(conn, row["movement_id"])
        return movement_detail(conn, row["movement_id"])


@app.delete("/api/tank-legs/{leg_id}")
def delete_tank_leg(leg_id: int):
    with db.session() as conn:
        row = conn.execute("SELECT movement_id FROM tank_legs WHERE id = ?", (leg_id,)).fetchone()
        if not row:
            raise HTTPException(404, f"Tank leg {leg_id} not found")
        with conn:
            conn.execute("DELETE FROM tank_legs WHERE id = ?", (leg_id,))
            _touch(conn, row["movement_id"])
        return movement_detail(conn, row["movement_id"])


# --------------------------------------------------------------------------- projection & gauges

@app.get("/api/projection")
def projection(start: str | None = None, end: str | None = None, include_potential: bool = True):
    t = today()
    with db.session() as conn:
        ds = domain.load(conn)
    s = domain.parse_date(start) or (t - timedelta(days=30))
    e = domain.parse_date(end) or domain.horizon(ds, t)
    proj = domain.project(ds, max(e, t), include_potential=include_potential)
    moves_by_day: dict[str, list] = {}
    for m in ds.movements.values():
        if m["is_potential"] and not include_potential:
            continue
        if ds.legs.get(m["id"]):
            moves_by_day.setdefault(m["move_date"], []).append(
                {"id": m["id"], "code": m["move_code"], "potential": bool(m["is_potential"]),
                 "description": m.get("description")})
    gauges: dict[str, dict] = {}
    for g in ds.gauges:
        d = domain.parse_date(g["gauge_date"])
        prior = proj.prior_book.get((d, g["tank_id"]))
        gauges.setdefault(g["gauge_date"], {})[g["tank_id"]] = {
            "gauged_bbl": g["gauged_bbl"],
            "prior_book_bbl": prior if d > proj.start else None,
            "variance_bbl": g["gauged_bbl"] - prior if prior is not None and d > proj.start else None,
        }
    days = []
    day = s
    while day <= e:
        bal = {tid: proj.balance(day, tid) for tid in proj.tank_ids}
        iso = day.isoformat()
        days.append({
            "date": iso,
            "balances": bal,
            "states": {tid: domain.limit_state(ds.tank_by_id[tid], v) for tid, v in bal.items()},
            "lsfo": sum(v for tid, v in bal.items() if ds.tank_by_id[tid]["grade"] == "LSFO"),
            "hsfo": sum(v for tid, v in bal.items() if ds.tank_by_id[tid]["grade"] == "HSFO"),
            "moves": moves_by_day.get(iso, []),
            "gauges": gauges.get(iso),
        })
        day += timedelta(days=1)
    return {"today": t.isoformat(), "start": s.isoformat(), "end": e.isoformat(),
            "include_potential": include_potential, "tanks": ds.tanks, "days": days}


@app.get("/api/gauges")
def list_gauges():
    with db.session() as conn:
        ds = domain.load(conn)
    if not ds.gauges:
        return []
    last = max(domain.parse_date(g["gauge_date"]) for g in ds.gauges)
    proj = domain.project(ds, last)
    out = []
    for g in reversed(ds.gauges):
        d = domain.parse_date(g["gauge_date"])
        prior = proj.prior_book.get((d, g["tank_id"])) if d > proj.start else None
        out.append({**g, "prior_book_bbl": prior,
                    "variance_bbl": g["gauged_bbl"] - prior if prior is not None else None})
    return out


@app.get("/api/gauges/book")
def gauge_book(on: str):
    d = domain.parse_date(on)
    with db.session() as conn:
        ds = domain.load(conn)
    same_day = {g["id"] for g in ds.gauges if g["gauge_date"] == d.isoformat()}
    proj = domain.project(ds, d, skip_gauge_ids=same_day)
    existing = {g["tank_id"]: g for g in ds.gauges if g["id"] in same_day}
    return {
        "date": d.isoformat(),
        "tanks": [
            {"tank_id": t["id"], "grade": t["grade"], "book_bbl": proj.balance(d, t["id"]),
             "existing": existing.get(t["id"])}
            for t in ds.tanks
        ],
    }


@app.post("/api/gauges/batch")
def save_gauges(payload: dict = Body(...)):
    d = domain.parse_date(payload.get("gauge_date"))
    if not d:
        raise HTTPException(422, "gauge_date is required")
    entries = payload.get("entries") or []
    with db.session() as conn:
        with conn:
            for e in entries:
                _check_tank(conn, e.get("tank_id"))
                value = e.get("gauged_bbl")
                if value in (None, ""):
                    conn.execute("DELETE FROM gauges WHERE gauge_date = ? AND tank_id = ?", (d.isoformat(), e["tank_id"]))
                    continue
                conn.execute(
                    "INSERT INTO gauges (gauge_date, tank_id, gauged_bbl, notes) VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(gauge_date, tank_id) DO UPDATE SET gauged_bbl = excluded.gauged_bbl, "
                    "notes = excluded.notes",
                    (d.isoformat(), e["tank_id"], float(str(value).replace(",", "")), e.get("notes") or None),
                )
    return list_gauges()


@app.delete("/api/gauges/{gauge_id}")
def delete_gauge(gauge_id: int):
    with db.session() as conn:
        with conn:
            conn.execute("DELETE FROM gauges WHERE id = ?", (gauge_id,))
    return list_gauges()


# --------------------------------------------------------------------------- terms & paperwork

def _todo(conn) -> dict:
    t = today()
    ds = domain.load(conn)
    settings = config.load_settings()
    warnings, _ = domain.analyze(ds, t, settings)
    lines = domain.todo(ds, t, warnings, domain.parse_date(settings.get("paperwork_since")) or date.min)
    return {"today": t.isoformat(), "items": [x for x in lines if not x["done"]],
            "done": [x for x in lines if x["done"]]}


@app.get("/api/todo")
def todo():
    """Every open action in the order it is needed (the To Do tab), and the lines ticked off by hand."""
    with db.session() as conn:
        return _todo(conn)


def _todo_line(payload: dict) -> tuple[int, str]:
    movement_id, line = payload.get("movement_id"), payload.get("line")
    if isinstance(movement_id, bool) or not isinstance(movement_id, int) or not isinstance(line, str) or not line:
        raise HTTPException(422, "Say which line: its movement_id and line")
    return movement_id, line


@app.post("/api/todo/done")
def todo_done(payload: dict = Body(...)):
    """Tick a line off the To Do list by hand. It stays off for that movement until it is put back."""
    movement_id, line = _todo_line(payload)
    with db.session() as conn:
        with _writing(conn):
            _movement_or_404(conn, movement_id)
            lines = _todo(conn)
            if not any(x["movement_id"] == movement_id and x["line"] == line for x in lines["items"] + lines["done"]):
                raise HTTPException(404, "That line is no longer on the To Do list")
            stamp = _stamp()
            conn.execute(  # ticked twice: the first tick stands, with who made it and when
                "INSERT INTO todo_done (movement_id, line, done_at, done_by) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(movement_id, line) DO NOTHING", (movement_id, line, stamp["updated_at"], stamp["updated_by"]))
        return _todo(conn)


@app.post("/api/todo/reopen")
def todo_reopen(payload: dict = Body(...)):
    """Put a ticked-off line back on the To Do list."""
    movement_id, line = _todo_line(payload)
    with db.session() as conn:
        with _writing(conn):
            cur = conn.execute("DELETE FROM todo_done WHERE movement_id = ? AND line = ?", (movement_id, line))
            if cur.rowcount == 0:
                raise HTTPException(404, "That line was not ticked off")
        return _todo(conn)


def _check_month(month: str | None, label: str = "month") -> str:
    m = str(month or "").strip()
    try:
        if len(m) != 7 or m[4] != "-":
            raise ValueError
        date.fromisoformat(f"{m}-01")
    except ValueError:
        raise HTTPException(422, f"Not a {label}: {month!r} (use YYYY-MM)") from None
    return m


def _opt_month(value, label: str = "month") -> str | None:
    if value is None or (isinstance(value, str) and value.strip() == ""):
        return None
    return _check_month(str(value), label)


def _check_stem(raw: str | None) -> str:
    stem = str(raw or "").strip().upper()
    if not stem or "/" in stem:
        raise HTTPException(422, "Enter a term contract # (without '/')")
    return stem


def _term_exists(conn, stem: str) -> bool:
    return bool(
        conn.execute("SELECT 1 FROM term_contracts WHERE term_stem = ?", (stem,)).fetchone()
        or conn.execute("SELECT 1 FROM deal_legs WHERE term_stem = ?", (stem,)).fetchone()
    )


def _clean_term_fields(payload: dict, existing: dict | None = None) -> dict:
    """Validate and merge fields for `term_contracts`."""
    cur = dict(existing or {})
    out: dict = {
        "side": cur.get("side"),
        "counterparty": cur.get("counterparty"),
        "grade": cur.get("grade"),
        "incoterm": cur.get("incoterm"),
        "monthly_qty": cur.get("monthly_qty"),
        "monthly_unit": cur.get("monthly_unit") or "KB",
        "tolerance_pct": cur.get("tolerance_pct"),
        "start_month": cur.get("start_month"),
        "end_month": cur.get("end_month"),
        "archived": int(bool(cur.get("archived", 0))),
        "notes": cur.get("notes"),
    }
    if "side" in payload:
        s = str(payload["side"] or "").strip().upper() or None
        if s is not None and s not in ("BUY", "SELL"):
            raise HTTPException(422, "Term contract side must be BUY or SELL")
        out["side"] = s
    if "counterparty" in payload:
        out["counterparty"] = str(payload["counterparty"] or "").strip() or None
    if "grade" in payload:
        g = str(payload["grade"] or "").strip().upper() or None
        if g is not None and not lists.allowed("grades", g):
            raise HTTPException(422, f"Invalid grade {payload['grade']!r}")
        out["grade"] = g
    if "incoterm" in payload:
        inco = str(payload["incoterm"] or "").strip().upper() or None
        if inco is not None and not lists.allowed("incoterms", inco):
            raise HTTPException(422, f"Invalid incoterm {payload['incoterm']!r}")
        out["incoterm"] = inco
    if "monthly_unit" in payload and payload["monthly_unit"] not in (None, ""):
        unit = str(payload["monthly_unit"]).strip().upper()
        if unit not in UNITS:
            raise HTTPException(422, f"The unit is one of {', '.join(UNITS)}")
        out["monthly_unit"] = unit
    if "monthly_qty" in payload:
        raw = payload.get("monthly_qty")
        if raw in (None, ""):
            out["monthly_qty"] = None
        else:
            if isinstance(raw, bool):
                raise HTTPException(422, "The monthly volume must be more than zero")
            try:
                qty = float(str(raw).replace(",", ""))
            except ValueError:
                raise HTTPException(422, "The monthly volume is not a number") from None
            if not 0 < qty < float("inf"):
                raise HTTPException(422, "The monthly volume must be more than zero")
            out["monthly_qty"] = qty
    if "tolerance_pct" in payload:
        raw_tol = payload.get("tolerance_pct")
        if raw_tol in (None, ""):
            out["tolerance_pct"] = None
        else:
            if isinstance(raw_tol, bool):
                raise HTTPException(422, "Invalid tolerance %")
            try:
                tol = float(str(raw_tol).replace(",", ""))
            except ValueError:
                raise HTTPException(422, "Tolerance % is not a number") from None
            if not 0 <= tol <= 100:
                raise HTTPException(422, "Tolerance % must be between 0 and 100")
            out["tolerance_pct"] = tol
    if "start_month" in payload:
        out["start_month"] = _opt_month(payload.get("start_month"), "start month")
    if "end_month" in payload:
        out["end_month"] = _opt_month(payload.get("end_month"), "end month")
    if out["start_month"] and out["end_month"] and out["start_month"] > out["end_month"]:
        raise HTTPException(422, "Start month cannot be after end month")
    if "archived" in payload:
        out["archived"] = 1 if payload["archived"] in (True, 1, "1", "true", "True", "yes") else 0
    if "notes" in payload:
        out["notes"] = str(payload["notes"] or "").strip() or None
    return out


def _make_auto_stem(conn, counterparty: str | None, grade: str | None) -> str:
    """Generate a unique internal key `TC-<COUNTERPARTY>-<GRADE>` when a contract is created without a deal #."""
    parts = [re.sub(r"[^A-Z0-9]+", "-", (x or "").upper()).strip("-") for x in (counterparty, grade)]
    slug = "-".join(p for p in parts if p)[:30].strip("-") or "TERM"
    base = f"{domain.AUTO_STEM_PREFIX}{slug}"
    stem = base
    n = 2
    while _term_exists(conn, stem):
        stem = f"{base}-{n}"
        n += 1
    return stem


def _rename_term_stem(conn, old_stem: str, new_stem: str) -> None:
    """Cascade-rename a term contract stem across `term_contracts`, `term_months`, and `deal_legs`."""
    if old_stem == new_stem:
        return
    for r in conn.execute("SELECT DISTINCT movement_id FROM deal_legs WHERE term_stem = ?", (old_stem,)):
        _touch(conn, r["movement_id"])
    row = conn.execute("SELECT * FROM term_contracts WHERE term_stem = ?", (old_stem,)).fetchone()
    if row:
        fields = {k: row[k] for k in row.keys() if k != "term_stem"}
        _upsert_term_contract(conn, new_stem, fields)
        conn.execute("DELETE FROM term_contracts WHERE term_stem = ?", (old_stem,))
    conn.execute("UPDATE deal_legs SET term_stem = ? WHERE term_stem = ?", (new_stem, old_stem))
    conn.execute("UPDATE term_months SET term_stem = ? WHERE term_stem = ?", (new_stem, old_stem))


def _upsert_term_contract(conn, stem: str, fields: dict) -> None:
    cols = ["term_stem", *fields.keys()]
    placeholders = ", ".join("?" for _ in cols)
    updates = ", ".join(f"{k} = excluded.{k}" for k in fields)
    conn.execute(
        f"INSERT INTO term_contracts ({', '.join(cols)}) VALUES ({placeholders}) "
        f"ON CONFLICT(term_stem) DO UPDATE SET {updates}",
        (stem, *fields.values()),
    )


@app.get("/api/terms")
def terms(month: str | None = None, include_archived: bool = False):
    """Term contracts with their liftings, and for one month (this month unless given as YYYY-MM) lifted vs. volume."""
    m = _check_month(month) if month is not None else today().isoformat()[:7]
    with db.session() as conn:
        ds = domain.load(conn)
    return domain.term_summary(ds, m, include_archived=include_archived)


@app.post("/api/terms")
def create_term(payload: dict = Body(...)):
    """Manually add a term contract — identified by Counterparty & Grade (with an optional Deal / Contract #)."""
    raw_stem = str(payload.get("term_stem") or "").strip()
    fields = _clean_term_fields(payload, None)
    month = _opt_month(payload.get("month")) or today().isoformat()[:7]
    with db.session() as conn:
        with _writing(conn):
            if raw_stem:
                stem = _check_stem(raw_stem)
                if _term_exists(conn, stem):
                    raise HTTPException(409, f"Term contract {stem} already exists")
            else:
                if not fields["counterparty"] and not fields["grade"]:
                    raise HTTPException(422, "Enter a Counterparty (or Deal / Contract #) for the term contract")
                stem = _make_auto_stem(conn, fields["counterparty"], fields["grade"])
            _upsert_term_contract(conn, stem, fields)
        ds = domain.load(conn)
    summary = next((t for t in domain.term_summary(ds, month, include_archived=True) if t["term_stem"] == stem), None)
    return summary or {"term_stem": stem, **fields}


@app.put("/api/terms/{term_stem}")
def set_term_volume(term_stem: str, payload: dict = Body(...)):
    """Update a term contract's monthly volume or contract details; a blank quantity clears the default volume."""
    stem = _check_stem(term_stem)
    with db.session() as conn:
        with _writing(conn):
            if not _term_exists(conn, stem):
                raise HTTPException(404, f"No term contract {stem}")
            existing_row = conn.execute("SELECT * FROM term_contracts WHERE term_stem = ?", (stem,)).fetchone()
            existing = dict(existing_row) if existing_row else None
            fields = _clean_term_fields(payload, existing)

            if "new_stem" in payload:
                raw_new = str(payload.get("new_stem") or "").strip()
                if raw_new:
                    new_stem = _check_stem(raw_new)
                elif not domain.is_auto_stem(stem):
                    new_stem = _make_auto_stem(conn, fields["counterparty"], fields["grade"])
                else:
                    new_stem = stem
            else:
                new_stem = stem

            if new_stem != stem:
                if conn.execute("SELECT 1 FROM term_contracts WHERE term_stem = ?", (new_stem,)).fetchone():
                    raise HTTPException(409, f"Term contract {new_stem} already exists")
                _rename_term_stem(conn, stem, new_stem)

            has_meta = any(
                fields[k] is not None for k in ("side", "counterparty", "grade", "incoterm", "tolerance_pct",
                                                "start_month", "end_month", "notes")
            ) or bool(fields["archived"])
            has_legs = bool(conn.execute("SELECT 1 FROM deal_legs WHERE term_stem = ?", (new_stem,)).fetchone())

            # If a contract came solely from deal legs, has no extra metadata, and its monthly volume was cleared,
            # remove the empty row (unless it was created manually with 0 legs, in which case keep the contract).
            if fields["monthly_qty"] is None and not has_meta and has_legs:
                conn.execute("DELETE FROM term_contracts WHERE term_stem = ?", (new_stem,))
            else:
                _upsert_term_contract(conn, new_stem, fields)
    qty = fields["monthly_qty"]
    return {"term_stem": new_stem, "monthly_qty": qty, "monthly_unit": fields["monthly_unit"] if qty is not None else None}


@app.delete("/api/terms/{term_stem}")
def delete_term(term_stem: str):
    """Remove a term contract and detach any deal legs linked to it (movements themselves stay on the schedule)."""
    stem = _check_stem(term_stem)
    with db.session() as conn:
        with _writing(conn):
            if not _term_exists(conn, stem):
                raise HTTPException(404, f"No term contract {stem}")
            mids = [r["movement_id"] for r in conn.execute(
                "SELECT DISTINCT movement_id FROM deal_legs WHERE term_stem = ?", (stem,)
            )]
            cur = conn.execute(
                "UPDATE deal_legs SET term_stem = NULL, term_lifting_no = NULL, term_month = NULL WHERE term_stem = ?",
                (stem,),
            )
            for mid in mids:
                _touch(conn, mid)
            conn.execute("DELETE FROM term_months WHERE term_stem = ?", (stem,))
            conn.execute("DELETE FROM term_contracts WHERE term_stem = ?", (stem,))
    return {"deleted": stem, "detached_legs": cur.rowcount}


@app.put("/api/terms/{term_stem}/months/{month}")
def set_term_month(term_stem: str, month: str, payload: dict = Body(...)):
    """Set or clear a single month's target volume override or note for a term contract."""
    stem = _check_stem(term_stem)
    m = _check_month(month)
    raw = payload.get("target_qty")
    qty = None
    if raw not in (None, ""):
        if isinstance(raw, bool):
            raise HTTPException(422, "The target volume is not a number")
        try:
            qty = float(str(raw).replace(",", ""))
        except ValueError:
            raise HTTPException(422, "The target volume is not a number") from None
        if not 0 <= qty < float("inf"):
            raise HTTPException(422, "The target volume cannot be negative")
    unit = str(payload.get("target_unit") or "KB").strip().upper()
    if unit not in UNITS:
        raise HTTPException(422, f"The unit is one of {', '.join(UNITS)}")
    notes = str(payload.get("notes") or "").strip() or None
    with db.session() as conn:
        with _writing(conn):
            if not _term_exists(conn, stem):
                raise HTTPException(404, f"No term contract {stem}")
            if qty is None and notes is None:
                conn.execute("DELETE FROM term_months WHERE term_stem = ? AND month = ?", (stem, m))
            else:
                conn.execute(
                    "INSERT INTO term_months (term_stem, month, target_qty, target_unit, notes) VALUES (?, ?, ?, ?, ?) "
                    "ON CONFLICT(term_stem, month) DO UPDATE SET target_qty = excluded.target_qty, "
                    "target_unit = excluded.target_unit, notes = excluded.notes",
                    (stem, m, qty, unit if qty is not None else None, notes),
                )
    return {"term_stem": stem, "month": m, "target_qty": qty, "target_unit": unit if qty is not None else None, "notes": notes}


def _adjust_single_planned_tank(conn, movement_id: int, side: str, bbl_delta: float) -> bool:
    """When a deal leg's volume shifts and its movement has a single un-gauged planned tank leg in that direction,
    nudge `planned_bbl` by the same barrel delta so the movement stays balanced."""
    if side not in ("BUY", "SELL") or abs(bbl_delta) < 1e-6:
        return False
    sign = 1.0 if side == "BUY" else -1.0
    legs = [dict(r) for r in conn.execute("SELECT * FROM tank_legs WHERE movement_id = ?", (movement_id,))]
    matching = [leg for leg in legs if (leg.get("planned_bbl") or 0) * sign > 0]
    if len(matching) != 1 or matching[0].get("actual_bbl") is not None:
        return False
    new_planned = round(float(matching[0]["planned_bbl"]) + sign * bbl_delta, 2)
    conn.execute("UPDATE tank_legs SET planned_bbl = ? WHERE id = ?", (new_planned, matching[0]["id"]))
    return True


@app.post("/api/terms/{term_stem}/shift")
def shift_term_volume(term_stem: str, payload: dict = Body(...)):
    """Shift volume from one deal leg in a term contract onto another existing deal leg (or a newly scheduled lifting)."""
    stem = _check_stem(term_stem)
    from_id = payload.get("from_deal_id")
    if isinstance(from_id, bool) or not isinstance(from_id, int):
        raise HTTPException(422, "'from_deal_id' is required")
    create_to = bool(payload.get("create_to"))
    to_id = payload.get("to_deal_id")
    if not create_to:
        if isinstance(to_id, bool) or not isinstance(to_id, int):
            raise HTTPException(422, "Choose a destination deal leg (or create a new lifting)")
        if to_id == from_id:
            raise HTTPException(422, "Choose a different destination deal leg")

    raw_qty = payload.get("qty")
    if isinstance(raw_qty, bool) or raw_qty in (None, ""):
        raise HTTPException(422, "Enter the volume to shift")
    try:
        qty = float(str(raw_qty).replace(",", ""))
    except ValueError:
        raise HTTPException(422, "The volume to shift is not a number") from None
    if not 0 < qty < float("inf"):
        raise HTTPException(422, "The volume to shift must be more than zero")

    adjust_tank = bool(payload.get("adjust_planned_tank"))
    custom_note = str(payload.get("note") or "").strip() or None

    with db.session() as conn:
        with _writing(conn):
            src_row = conn.execute("SELECT * FROM deal_legs WHERE id = ?", (from_id,)).fetchone()
            if not src_row:
                raise HTTPException(404, f"Deal leg {from_id} not found")
            src = dict(src_row)
            if src.get("term_stem") != stem:
                raise HTTPException(422, f"Deal leg {from_id} does not belong to {stem}")
            if src.get("contract_qty") is None:
                raise HTTPException(422, "Enter a quantity on the source deal before shifting volume from it")
            src_mov = _movement_or_404(conn, src["movement_id"])

            unit = str(payload.get("unit") or src["contract_unit"]).strip().upper()
            if unit not in UNITS:
                raise HTTPException(422, f"The unit is one of {', '.join(UNITS)}")

            src_factor = float(src.get("est_bbl_per_unit") or default_bbl_per_unit(src["contract_unit"], src.get("grade")))
            if unit == src["contract_unit"]:
                delta_src = qty
                shifted_bbl = qty * src_factor
            else:
                shifted_bbl = domain.contract_bbl(qty, unit, src.get("grade"))
                delta_src = round(shifted_bbl / src_factor, 4)

            new_src_qty = round(float(src["contract_qty"]) - delta_src, 4)
            if new_src_qty < -1e-6:
                raise HTTPException(
                    422,
                    f"Cannot shift {qty:g} {unit.lower()}: source deal only has {src['contract_qty']:g} {src['contract_unit'].lower()}",
                )
            new_src_qty = max(0.0, new_src_qty)

            if create_to:
                ds = domain.load(conn)
                t_info = next((t for t in domain.term_summary(ds, None, include_archived=True) if t["term_stem"] == stem), None)
                move_date_raw = payload.get("new_move_date") or today().isoformat()
                move_date = clean("movements", {"move_date": move_date_raw})["move_date"]
                new_t_month = _opt_month(payload.get("new_term_month"), "quota month")
                if new_t_month == move_date[:7]:
                    new_t_month = None
                next_no = t_info["next_lifting_no"] if t_info else 1
                next_trade = t_info["next_trade_number"] if t_info else None
                cp = src.get("counterparty") or (t_info["counterparty"] if t_info else None)
                fallback_who = cp or (t_info["title"] if t_info else stem)
                verb = "Buy" if src["side"] == "BUY" else "Sell"
                desc = f"{verb} {qty:g} {unit.lower()} {src.get('grade') or ''} {'from' if src['side'] == 'BUY' else 'to'} {fallback_who}".replace("  ", " ").strip()
                to_mid = _insert(conn, "movements", {
                    "move_code": domain.next_move_code(conn, move_date),
                    "move_date": move_date,
                    "stage": "Booked",
                    "is_potential": 0,
                    "movement_type": src_mov["movement_type"],
                    "location": src_mov["location"],
                    "description": desc,
                    "sort_order": _end_of_day(conn, move_date),
                    "updated_by": sharing.caller().name,
                })
                src_label = f"#{src['term_lifting_no']}" if src.get("term_lifting_no") is not None else (src.get("trade_number") or f"leg {src['id']}")
                to_label = f"#{next_no}" if next_no is not None else (next_trade or "new lifting")
                to_id = _insert(conn, "deal_legs", {
                    "movement_id": to_mid,
                    "side": src["side"],
                    "trade_number": next_trade,
                    "counterparty": cp,
                    "grade": src.get("grade"),
                    "incoterm": src.get("incoterm"),
                    "contract_qty": round(qty, 4),
                    "contract_unit": unit,
                    "est_bbl_per_unit": src_factor if unit == src["contract_unit"] else default_bbl_per_unit(unit, src.get("grade")),
                    "is_platts_window": src.get("is_platts_window", 0),
                    "platts_spec": src.get("platts_spec"),
                    "term_stem": stem,
                    "term_lifting_no": next_no,
                    "term_month": new_t_month,
                    "notes": custom_note or f"+{qty:g} {unit.lower()} shifted from {src_label}",
                    "api_gravity": src.get("api_gravity") if unit == "MT" else None,
                    "api_slider": src.get("api_slider", 0),
                    "visc_slider": src.get("visc_slider", 0),
                    "flash_slider": src.get("flash_slider", 0),
                })
                _touch(conn, to_mid)
            else:
                dst_row = conn.execute("SELECT * FROM deal_legs WHERE id = ?", (to_id,)).fetchone()
                if not dst_row:
                    raise HTTPException(404, f"Deal leg {to_id} not found")
                dst = dict(dst_row)
                if dst.get("term_stem") != stem:
                    raise HTTPException(422, f"Deal leg {to_id} does not belong to {stem}")
                _movement_or_404(conn, dst["movement_id"])
                dst_factor = float(
                    dst.get("est_bbl_per_unit")
                    or default_bbl_per_unit(dst["contract_unit"], dst.get("grade") or src.get("grade"))
                )
                delta_dst = qty if unit == dst["contract_unit"] else round(shifted_bbl / dst_factor, 4)
                new_dst_qty = round(float(dst.get("contract_qty") or 0.0) + delta_dst, 4)

                src_label = f"#{src['term_lifting_no']}" if src.get("term_lifting_no") is not None else (src.get("trade_number") or f"leg {src['id']}")
                to_label = f"#{dst['term_lifting_no']}" if dst.get("term_lifting_no") is not None else (dst.get("trade_number") or f"leg {dst['id']}")
                dst_note = _append_note(dst.get("notes"), custom_note or f"+{qty:g} {unit.lower()} shifted from {src_label}")
                _update(conn, "deal_legs", to_id, {"contract_qty": new_dst_qty, "notes": dst_note})
                if adjust_tank and dst["movement_id"] != src["movement_id"]:
                    _adjust_single_planned_tank(conn, dst["movement_id"], dst["side"], shifted_bbl)
                to_mid = dst["movement_id"]
                _touch(conn, to_mid)

            src_note = _append_note(src.get("notes"), custom_note or f"−{qty:g} {unit.lower()} shifted to {to_label}")
            _update(conn, "deal_legs", from_id, {"contract_qty": new_src_qty, "notes": src_note})
            if adjust_tank and (create_to or to_mid != src["movement_id"]):
                _adjust_single_planned_tank(conn, src["movement_id"], src["side"], -shifted_bbl)
            _touch(conn, src["movement_id"])

    return {
        "term_stem": stem,
        "from_deal_id": from_id,
        "to_deal_id": to_id,
        "from_movement_id": src["movement_id"],
        "to_movement_id": to_mid,
        "shifted_bbl": round(shifted_bbl, 2),
    }


@app.post("/api/terms/{term_stem}/schedule")
def schedule_term_lifting(term_stem: str, payload: dict = Body(...)):
    """Create a new scheduled movement pre-populated from a term contract (next .NNN trade # and nominated qty)."""
    stem = _check_stem(term_stem)
    with db.session() as conn:
        with _writing(conn):
            ds = domain.load(conn)
            month_hint = _opt_month(payload.get("term_month")) or today().isoformat()[:7]
            t = next((x for x in domain.term_summary(ds, month_hint, include_archived=True) if x["term_stem"] == stem), None)
            if not t:
                raise HTTPException(404, f"No term contract {stem}")

            default_date = today().isoformat() if today().isoformat()[:7] == month_hint else f"{month_hint}-01"
            mov_in = {
                "move_date": payload.get("move_date") or default_date,
                "window_start": payload.get("window_start"),
                "window_end": payload.get("window_end"),
                "stage": "Booked",
                "is_potential": payload.get("is_potential", False),
                "movement_type": payload.get("movement_type") or t["default_movement_type"] or "BARGE",
                "location": payload.get("location") or t["default_location"] or "BOSTCO",
                "transport": payload.get("transport"),
                "description": payload.get("description"),
            }
            mov_vals = clean("movements", mov_in, required=("move_date", "movement_type", "location"))

            side = payload.get("side") or t["explicit_side"] or (t["side"] if t["side"] in ("BUY", "SELL") else "SELL")
            cp = payload["counterparty"] if "counterparty" in payload else t["counterparty"]
            grade = payload["grade"] if "grade" in payload else (
                t["explicit_grade"] or (t["grade"].split(", ")[0] if t["grade"] else None)
            )
            incoterm = payload["incoterm"] if "incoterm" in payload else t["incoterm"]
            unit = payload.get("contract_unit") or t["month_detail"]["effective_unit"] or t["monthly_unit"] or "KB"
            lift_no = payload["term_lifting_no"] if "term_lifting_no" in payload else t["next_lifting_no"]
            trade_no = payload["trade_number"] if "trade_number" in payload else t["next_trade_number"]
            t_month = _opt_month(payload.get("term_month"), "quota month")
            if t_month == mov_vals["move_date"][:7]:
                t_month = None

            if domain.is_auto_stem(stem) and trade_no:
                p_stem, p_lift = parse_term(str(trade_no).strip().upper())
                if p_stem and not _term_exists(conn, p_stem):
                    _rename_term_stem(conn, stem, p_stem)
                    stem = p_stem
                    if "term_lifting_no" not in payload and p_lift is not None:
                        lift_no = p_lift

            deal_in = {
                "side": side,
                "trade_number": trade_no,
                "counterparty": cp,
                "grade": grade,
                "incoterm": incoterm,
                "contract_qty": payload.get("contract_qty"),
                "contract_unit": unit,
                "term_stem": stem,
                "term_lifting_no": lift_no,
                "term_month": t_month,
                "notes": payload.get("notes"),
            }
            deal_vals = clean("deal_legs", deal_in, required=("side",))
            deal_vals = _deal_defaults(deal_vals, None, deal_in)

            if not mov_vals.get("description"):
                verb = "Buy" if deal_vals["side"] == "BUY" else "Sell"
                q_txt = (
                    f"{deal_vals['contract_qty']:g} {deal_vals['contract_unit'].lower()}"
                    if deal_vals.get("contract_qty") is not None else ""
                )
                who_txt = f"{'from' if deal_vals['side'] == 'BUY' else 'to'} {cp or t['title']}"
                mov_vals["description"] = " ".join(p for p in (verb, q_txt, deal_vals.get("grade"), who_txt) if p)

            mov_vals["move_code"] = domain.next_move_code(conn, mov_vals["move_date"])
            mov_vals["sort_order"] = _end_of_day(conn, mov_vals["move_date"])
            mov_vals["updated_by"] = sharing.caller().name
            mid = _insert(conn, "movements", mov_vals)
            deal_vals["movement_id"] = mid
            _insert(conn, "deal_legs", deal_vals)
            sharing.caller().touched.add(mid)
        return movement_detail(conn, mid)


@app.post("/api/terms/{term_stem}/attach")
def attach_to_term(term_stem: str, payload: dict = Body(...)):
    """Link an existing deal leg (or an existing movement with no deal legs yet) to a term contract."""
    stem = _check_stem(term_stem)
    deal_id = payload.get("deal_id")
    movement_id = payload.get("movement_id")
    with db.session() as conn:
        with _writing(conn):
            ds = domain.load(conn)
            t = next((x for x in domain.term_summary(ds, None, include_archived=True) if x["term_stem"] == stem), None)
            if not t:
                raise HTTPException(404, f"No term contract {stem}")
            lift_no = payload.get("term_lifting_no")
            if lift_no in (None, ""):
                lift_no = t["next_lifting_no"]
            else:
                if isinstance(lift_no, bool):
                    raise HTTPException(422, "Invalid lifting #")
                try:
                    lift_no = int(lift_no)
                except (TypeError, ValueError):
                    raise HTTPException(422, "Invalid lifting #") from None

            t_month = _opt_month(payload.get("term_month"), "quota month")
            fill_trade = bool(payload.get("assign_trade_number"))

            if deal_id is not None:
                if isinstance(deal_id, bool) or not isinstance(deal_id, int):
                    raise HTTPException(422, "Invalid 'deal_id'")
                row = conn.execute("SELECT * FROM deal_legs WHERE id = ?", (deal_id,)).fetchone()
                if not row:
                    raise HTTPException(404, f"Deal leg {deal_id} not found")
                d = dict(row)
                m = _movement_or_404(conn, d["movement_id"])
                cand_trade = str(payload["trade_number"]).strip().upper() if payload.get("trade_number") else d.get("trade_number")
                if domain.is_auto_stem(stem) and cand_trade:
                    p_stem, p_lift = parse_term(cand_trade)
                    if p_stem and not _term_exists(conn, p_stem):
                        _rename_term_stem(conn, stem, p_stem)
                        stem = p_stem
                        if payload.get("term_lifting_no") in (None, "") and p_lift is not None:
                            lift_no = p_lift
                updates: dict = {
                    "term_stem": stem,
                    "term_lifting_no": lift_no,
                    "term_month": None if t_month == m["move_date"][:7] else t_month,
                }
                if "trade_number" in payload and payload["trade_number"]:
                    updates["trade_number"] = str(payload["trade_number"]).strip().upper()
                elif fill_trade and not d.get("trade_number") and t["next_trade_number"]:
                    updates["trade_number"] = f"{stem}.{lift_no:03d}" if lift_no is not None else t["next_trade_number"]
                if not d.get("counterparty") and t["counterparty"]:
                    updates["counterparty"] = t["counterparty"]
                if not d.get("grade") and t["explicit_grade"]:
                    updates["grade"] = t["explicit_grade"]
                _update(conn, "deal_legs", deal_id, updates)
                _touch(conn, d["movement_id"])
                target_mid = d["movement_id"]
            elif movement_id is not None:
                if isinstance(movement_id, bool) or not isinstance(movement_id, int):
                    raise HTTPException(422, "Invalid 'movement_id'")
                m = _movement_or_404(conn, movement_id)
                side = t["explicit_side"] or (t["side"] if t["side"] in ("BUY", "SELL") else "SELL")
                unit = t["monthly_unit"] or "KB"
                grade = t["explicit_grade"] or (t["grade"].split(", ")[0] if t["grade"] else None)
                trade_no = (
                    str(payload["trade_number"]).strip().upper()
                    if payload.get("trade_number")
                    else (f"{stem}.{lift_no:03d}" if fill_trade and t["next_trade_number"] and lift_no is not None else None)
                )
                _insert(conn, "deal_legs", {
                    "movement_id": movement_id,
                    "side": side,
                    "trade_number": trade_no,
                    "counterparty": t["counterparty"],
                    "grade": grade,
                    "incoterm": t["incoterm"],
                    "contract_unit": unit,
                    "est_bbl_per_unit": default_bbl_per_unit(unit, grade),
                    "term_stem": stem,
                    "term_lifting_no": lift_no,
                    "term_month": None if t_month == m["move_date"][:7] else t_month,
                })
                _touch(conn, movement_id)
                target_mid = movement_id
            else:
                raise HTTPException(422, "Provide either 'deal_id' or 'movement_id'")
        return movement_detail(conn, target_mid)


@app.get("/api/paperwork")
def paperwork():
    with db.session() as conn:
        ds = domain.load(conn)
    warnings, _ = domain.analyze(ds, today(), config.load_settings())
    out = []
    for m in ds.movements.values():
        for w in warnings.get(m["id"], []):
            if w["code"] == "paperwork":
                out.append({"movement_id": m["id"], "move_code": m["move_code"], "move_date": m["move_date"],
                            "description": m.get("description"), "stage": m["stage"],
                            "movement_type": m["movement_type"], "missing": w["missing"]})
    out.sort(key=lambda x: x["move_date"])
    return out


# --------------------------------------------------------------------------- documents

def _doc_or_404(conn, doc_id: int) -> dict:
    row = conn.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()
    if not row:
        raise HTTPException(404, f"Document {doc_id} not found")
    return dict(row)


@app.get("/api/documents")
def list_documents(unassigned: bool = False):
    with db.session() as conn:
        # "Unassigned" = waiting to be linked to a movement; a certificate filed on the COAs tab is not.
        where = " WHERE movement_id IS NULL AND id NOT IN (SELECT document_id FROM coas)" if unassigned else ""
        sql = "SELECT * FROM documents" + where + " ORDER BY added_at DESC"
        docs = [dict(r) for r in conn.execute(sql)]
    for d in docs:
        try:
            d["exists"] = vault.abs_path(d["rel_path"]).exists()
        except ValueError:
            d["exists"] = False
    return docs


@app.post("/api/documents/upload")
def upload_documents(files: list[UploadFile] = File(...), movement_id: int | None = Form(None),
                     doc_type: str | None = Form(None)):
    if doc_type and not lists.allowed("doc_types", doc_type):
        raise HTTPException(422, f"Invalid doc_type {doc_type!r}")
    results = []
    with db.session() as conn:
        movement = _movement_or_404(conn, movement_id) if movement_id else None
        for upload in files:
            filename = os.path.basename(upload.filename or "document")
            fd, tmp_name = tempfile.mkstemp(dir=vault.staging_dir(), suffix=".upload")
            tmp = Path(tmp_name)
            h = hashlib.sha256()
            try:
                with os.fdopen(fd, "wb") as out:
                    for chunk in iter(lambda: upload.file.read(1024 * 1024), b""):
                        h.update(chunk)
                        out.write(chunk)
                digest = h.hexdigest()
                existing = conn.execute("SELECT * FROM documents WHERE sha256 = ?", (digest,)).fetchone()
                if existing:
                    existing = dict(existing)
                    if existing["movement_id"] is None and movement:
                        new_rel = vault.relocate(existing["rel_path"], vault.folder_for(movement))
                        with conn:
                            conn.execute("UPDATE documents SET movement_id = ?, rel_path = ? WHERE id = ?",
                                         (movement["id"], new_rel, existing["id"]))
                            _touch(conn, movement["id"])
                        results.append({"filename": filename, "status": "linked", "document_id": existing["id"]})
                    else:
                        where = None
                        if existing["movement_id"]:
                            mv = conn.execute("SELECT move_code FROM movements WHERE id = ?",
                                              (existing["movement_id"],)).fetchone()
                            where = mv["move_code"] if mv else None
                        results.append({"filename": filename, "status": "duplicate", "document_id": existing["id"],
                                        "existing_filename": existing["filename"], "linked_to": where})
                    continue
                rel = vault.place_file(tmp, vault.folder_for(movement), filename)
                with conn:
                    doc_id = _insert(conn, "documents", {
                        "movement_id": movement["id"] if movement else None,
                        "doc_type": doc_type or vault.guess_doc_type(filename),
                        "filename": filename, "rel_path": rel, "sha256": digest,
                    })
                    if movement:
                        _touch(conn, movement["id"])
                results.append({"filename": filename, "status": "added", "document_id": doc_id, "rel_path": rel})
            finally:
                tmp.unlink(missing_ok=True)
    return {"results": results}


@app.put("/api/documents/{doc_id}")
def update_document(doc_id: int, payload: dict = Body(...)):
    values = clean("documents", payload)
    with db.session() as conn:
        doc = _doc_or_404(conn, doc_id)
        if "movement_id" in values and values["movement_id"] != doc["movement_id"]:
            movement = _movement_or_404(conn, values["movement_id"]) if values["movement_id"] else None
            filed = conn.execute("SELECT tank_id FROM coas WHERE document_id = ?", (doc_id,)).fetchone()
            # Unlinked from its movement, a tank's certificate goes back with the tank's others.
            folder = _coa_folder(filed["tank_id"]) if filed and not movement else vault.folder_for(movement)
            values["rel_path"] = vault.relocate(doc["rel_path"], folder)
        with conn:
            _update(conn, "documents", doc_id, values)
            if "movement_id" in values and values["movement_id"] != doc["movement_id"] and doc["movement_id"] is not None:
                conn.execute("UPDATE delivery_units SET document_id = NULL WHERE document_id = ? AND movement_id = ?",
                             (doc_id, doc["movement_id"]))
            for mid in {doc["movement_id"], values.get("movement_id")} - {None}:
                _touch(conn, mid)
        return _doc_or_404(conn, doc_id)


@app.delete("/api/documents/{doc_id}")
def delete_document(doc_id: int):
    with db.session() as conn:
        doc = _doc_or_404(conn, doc_id)
        unit_moves = [r["movement_id"] for r in conn.execute(
            "SELECT DISTINCT movement_id FROM delivery_units WHERE document_id = ?", (doc_id,))]
        with conn:
            conn.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
            conn.execute("DELETE FROM coas WHERE document_id = ?", (doc_id,))
            conn.execute("UPDATE delivery_units SET document_id = NULL WHERE document_id = ?", (doc_id,))
            for mid in ({doc["movement_id"], *unit_moves} - {None}):
                _touch(conn, mid)
    vault.remove_file(doc["rel_path"])
    return {"deleted": doc_id}


INLINE_TYPES = (".pdf", ".txt", ".png", ".jpg", ".jpeg", ".gif")


@app.get("/api/documents/{doc_id}/file")
def document_file(doc_id: int):
    """The file itself, for a browser on another PC ("Open" on the host PC launches it there instead)."""
    with db.session() as conn:
        doc = _doc_or_404(conn, doc_id)
    try:
        path = vault.abs_path(doc["rel_path"])
    except ValueError:
        raise HTTPException(404, "The document's path is outside the document vault") from None
    if not path.is_file():
        raise HTTPException(404, "The file is not on the host PC (OneDrive may not have downloaded it yet)")
    inline = path.suffix.lower() in INLINE_TYPES
    return FileResponse(path, filename=doc["filename"], content_disposition_type="inline" if inline else "attachment")


@app.post("/api/documents/{doc_id}/open")
def open_document(doc_id: int):
    with db.session() as conn:
        doc = _doc_or_404(conn, doc_id)
    try:
        vault.open_native(doc["rel_path"])
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from None
    return {"ok": True}


@app.post("/api/documents/{doc_id}/reveal")
def reveal_document(doc_id: int):
    with db.session() as conn:
        doc = _doc_or_404(conn, doc_id)
    vault.reveal(doc["rel_path"])
    return {"ok": True}


@app.post("/api/documents/{doc_id}/copy")
def copy_document(doc_id: int):
    """Put the document file onto the host PC's Windows clipboard (CF_HDROP) so Ctrl+V pastes it into Outlook."""
    with db.session() as conn:
        doc = _doc_or_404(conn, doc_id)
    try:
        copied = vault.copy_file_to_clipboard(doc["rel_path"], doc["filename"])
    except ValueError:
        raise HTTPException(404, "The document's path is outside the document vault") from None
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from None
    except OSError as exc:
        raise HTTPException(500, f"Could not copy file to the Windows clipboard: {exc}") from None
    return {"ok": True, "filename": copied.name}


@app.post("/api/documents/auto-match")
def auto_match():
    with db.session() as conn:
        ds = domain.load(conn)
    index = vault.build_index(ds)
    return {"results": [vault.match_document(d, ds, index) for d in ds.unassigned_docs]}


# --------------------------------------------------------------------------- certificates of analysis

def _coa_folder(tank_id) -> str:
    return f"Documents/COA/{vault.sanitize(tank_id) if tank_id else '_No tank'}"


def _coa_text(doc: dict):
    """(text, sent, sender, problem) for a filed certificate: PDF / email text, or spreadsheet cells."""
    try:
        message = _message_for(doc)
    except mailread.Unreadable as exc:
        return "", None, "", str(exc)
    if message is not None:
        return message.full_text(), (message.sent if message.is_mail else None), message.sender_email, None
    try:
        return vault.extract_text(vault.abs_path(doc["rel_path"])), None, "", None
    except ValueError:
        return "", None, "", "The document's path is outside the document vault."


def _coa_view(row: dict, t: date) -> dict:
    out = dict(row)
    out["specs"] = json.loads(row["specs"] or "[]")
    out["age_days"] = (t - domain.parse_date(row["sample_date"])).days
    return out


def _movements_for_coa(ds: domain.Dataset) -> list[dict]:
    out = []
    for mid, m in sorted(ds.movements.items(), key=lambda kv: (kv[1]["move_date"], kv[0]), reverse=True):
        m_deals = ds.deals.get(mid, [])
        cps = list(dict.fromkeys(d["counterparty"] for d in m_deals if d.get("counterparty")))
        grades = list(dict.fromkeys(d["grade"] for d in m_deals if d.get("grade")))
        sides = list(dict.fromkeys(d["side"] for d in m_deals if d.get("side") and d["side"] != "INTERNAL"))
        out.append({
            "id": mid,
            "move_code": m["move_code"],
            "move_date": m["move_date"],
            "movement_type": m["movement_type"],
            "transport": m.get("transport") or "",
            "location": m["location"],
            "description": (m.get("description") or "").split("\n")[0],
            "counterparty": " / ".join(cps),
            "grade": "/".join(grades),
            "side": "/".join(sides),
            "units": [{"id": u["id"], "name": u["name"], "unit_type": u["unit_type"]} for u in ds.units.get(mid, [])],
        })
    return out


@app.get("/api/coas")
def list_coas():
    """Every filed certificate (newest first), the latest one per tank, delivery vessel/barge COAs, and COA files waiting."""
    t = today()
    with db.session() as conn:
        ds = domain.load(conn)
        rows = [dict(r) for r in conn.execute(
            "SELECT c.*, d.filename, d.doc_type, d.movement_id, d.added_at FROM coas c "
            "JOIN documents d ON d.id = c.document_id ORDER BY c.sample_date DESC, c.id DESC")]
        waiting = [dict(r) for r in conn.execute(
            f"SELECT id, filename, doc_type, movement_id, added_at FROM documents WHERE doc_type IN {db._in(coa.COA_DOC_TYPES)} "
            "AND id NOT IN (SELECT document_id FROM coas) "
            "AND id NOT IN (SELECT document_id FROM delivery_units WHERE document_id IS NOT NULL) "
            "ORDER BY added_at DESC, id DESC")]
    code = lambda mid: ds.movements[mid]["move_code"] if mid in ds.movements else None  # noqa: E731
    coas, latest, counts = [], {}, {}
    for row in rows:
        view = _coa_view(row, t)
        view["move_code"] = code(row["movement_id"])
        tank_id = row["tank_id"]
        view["latest"] = bool(tank_id) and tank_id not in latest
        if tank_id:
            counts[tank_id] = counts.get(tank_id, 0) + 1
            if view["latest"]:
                # What has come into the tank since: the reason a certificate stops describing it.
                view["since"] = coa.received_since(ds, tank_id, row["sample_date"], t)
                latest[tank_id] = view
        coas.append(view)
    for d in waiting:
        d["move_code"] = code(d["movement_id"])

    unit_records = export_xlsx.domain_unit_records(ds)
    unit_records.sort(key=lambda r: (r["effective_date"], r["move_date"], r["id"]), reverse=True)

    return {
        "today": t.isoformat(),
        "catalog": coa.CATALOG,
        "tanks": [{"id": tk["id"], "grade": tk["grade"], "latest": latest.get(tk["id"]), "count": counts.get(tk["id"], 0)}
                  for tk in ds.tanks],
        "coas": coas,
        "waiting": waiting,
        "delivery_units": unit_records,
        "movements": _movements_for_coa(ds),
    }


@app.get("/api/coas/read/{document_id}")
def read_coa(document_id: int):
    """What the file says: tank, date and specs for the user to check. Nothing is written."""
    t = today()
    with db.session() as conn:
        ds = domain.load(conn)
        doc = _doc_or_404(conn, document_id)
        existing = conn.execute("SELECT * FROM coas WHERE document_id = ?", (document_id,)).fetchone()
        tank_ids = [tk["id"] for tk in ds.tanks]
    text, sent, sender, problem = _coa_text(doc)
    return {
        "document": {k: doc[k] for k in ("id", "filename", "doc_type", "movement_id")},
        "existing": _coa_view(dict(existing), t) if existing else None,
        "problem": problem,
        "catalog": coa.CATALOG,
        "movements": _movements_for_coa(ds),
        **coa.propose(doc["filename"], text, tank_ids, t, sent, sender),
    }


@app.post("/api/coas")
def save_coa(payload: dict = Body(...)):
    """File a document as a tank's certificate (or change one already filed): tank, date, lab, specs, and optional movement link."""
    try:
        document_id = int(payload.get("document_id"))
    except (TypeError, ValueError):
        raise HTTPException(422, "document_id is required") from None
    tank_id = payload.get("tank_id") or None
    has_movement_id = "movement_id" in payload
    target_mid = None
    if has_movement_id and payload.get("movement_id") not in (None, ""):
        try:
            target_mid = int(payload["movement_id"])
        except (TypeError, ValueError):
            raise HTTPException(422, "movement_id must be an integer or null") from None
    try:
        sample_date = date.fromisoformat(str(payload.get("sample_date") or ""))
    except ValueError:
        raise HTTPException(422, "Enter the date the sample was taken") from None
    if sample_date > today() + timedelta(days=1):
        raise HTTPException(422, "The sample date is in the future")
    try:
        specs = coa.clean_specs(payload.get("specs") or [])
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    values = {
        "tank_id": tank_id, "sample_date": sample_date.isoformat(),
        "lab": " ".join(str(payload.get("lab") or "").split())[:60] or None,
        "notes": (str(payload.get("notes") or "").strip()[:2000] or None),
        "specs": json.dumps(specs, ensure_ascii=False),
        **_stamp(),
    }
    with db.session() as conn:
        _check_tank(conn, tank_id)
        with _writing(conn):
            doc = _doc_or_404(conn, document_id)
            old_mid = doc["movement_id"]
            target_m = _movement_or_404(conn, target_mid) if (has_movement_id and target_mid is not None) else None
            existing = conn.execute("SELECT id FROM coas WHERE document_id = ?", (document_id,)).fetchone()
            if existing:
                _update(conn, "coas", existing["id"], values)
                coa_id = existing["id"]
            else:
                coa_id = _insert(conn, "coas", {"document_id": document_id, **values})

            if has_movement_id and target_mid != old_mid:
                folder = vault.folder_for(target_m) if target_m else _coa_folder(tank_id)
                changes = {
                    "movement_id": target_mid,
                    "rel_path": vault.relocate(doc["rel_path"], folder),
                }
                if not target_m and doc["doc_type"] not in coa.COA_DOC_TYPES:
                    changes["doc_type"] = "COA"
                _update(conn, "documents", document_id, changes)
                if old_mid is not None:
                    conn.execute(
                        "UPDATE delivery_units SET document_id = NULL WHERE document_id = ? AND movement_id = ?",
                        (document_id, old_mid),
                    )
                for mid_touch in ({old_mid, target_mid} - {None}):
                    _touch(conn, mid_touch)
            elif doc["movement_id"] is None:
                # Not on a movement: keep it with the tank's other certificates instead of _Unassigned.
                changes = {"rel_path": vault.relocate(doc["rel_path"], _coa_folder(tank_id))}
                if doc["doc_type"] not in coa.COA_DOC_TYPES:
                    changes["doc_type"] = "COA"
                _update(conn, "documents", document_id, changes)
        row = conn.execute("SELECT c.*, d.filename, d.doc_type, d.movement_id, d.added_at FROM coas c "
                           "JOIN documents d ON d.id = c.document_id WHERE c.id = ?", (coa_id,)).fetchone()
        view = _coa_view(dict(row), today())
        if row["movement_id"]:
            mv = conn.execute("SELECT move_code FROM movements WHERE id = ?", (row["movement_id"],)).fetchone()
            view["move_code"] = mv["move_code"] if mv else None
        else:
            view["move_code"] = None
        return view


@app.delete("/api/coas/{coa_id}")
def delete_coa(coa_id: int):
    """Remove a certificate from the COAs tab. Its file goes too, unless it is also filed on a movement."""
    with db.session() as conn:
        with _writing(conn):
            row = conn.execute("SELECT * FROM coas WHERE id = ?", (coa_id,)).fetchone()
            if not row:
                raise HTTPException(404, f"Certificate {coa_id} not found")
            doc = conn.execute("SELECT * FROM documents WHERE id = ?", (row["document_id"],)).fetchone()
            conn.execute("DELETE FROM coas WHERE id = ?", (coa_id,))
            file_kept = bool(doc and doc["movement_id"])
            if doc and not file_kept:
                conn.execute("DELETE FROM documents WHERE id = ?", (doc["id"],))
    if doc and not file_kept:
        vault.remove_file(doc["rel_path"])
    return {"deleted": coa_id, "file_kept": file_kept}


# --------------------------------------------------------------------------- per-delivery vessels & barges (delivery_units)

def _unit_or_404(conn, unit_id: int) -> dict:
    row = conn.execute("SELECT * FROM delivery_units WHERE id = ?", (unit_id,)).fetchone()
    if not row:
        raise HTTPException(404, f"Delivery unit {unit_id} not found")
    return dict(row)


def _joined_unit_names(conn, movement_id: int) -> str:
    rows = conn.execute(
        "SELECT name FROM delivery_units WHERE movement_id = ? ORDER BY sort_order, id",
        (movement_id,),
    ).fetchall()
    seen: set[str] = set()
    names: list[str] = []
    for r in rows:
        nm = " ".join(str(r["name"] or "").split())
        if not nm or nm.upper() in ("TBN", "TBD"):
            continue
        if nm.upper() not in seen:
            seen.add(nm.upper())
            names.append(nm)
    return " / ".join(names)


def _sync_movement_transport(conn, movement_id: int, previous_joined: str) -> None:
    """Keep movements.transport in step with its vessel/barge units unless a custom transport string was typed."""
    m = conn.execute("SELECT transport FROM movements WHERE id = ?", (movement_id,)).fetchone()
    if not m:
        return
    cur = " ".join(str(m["transport"] or "").split())
    new_joined = _joined_unit_names(conn, movement_id)
    if new_joined:
        if not cur or cur.upper() in ("TBN", "TBD") or (previous_joined and cur == previous_joined):
            conn.execute("UPDATE movements SET transport = ? WHERE id = ?", (new_joined, movement_id))
    elif previous_joined and cur == previous_joined:
        conn.execute("UPDATE movements SET transport = NULL WHERE id = ?", (movement_id,))


def _attach_unit_document(conn, doc_id: int | None, movement: dict, moving_unit_id: int | None = None) -> None:
    """Ensure a certificate attached to a vessel/barge exists and is filed on the target delivery's movement."""
    if doc_id is None:
        return
    doc = _doc_or_404(conn, doc_id)
    old_doc_mid = doc["movement_id"]
    if old_doc_mid == movement["id"]:
        return
    if old_doc_mid is not None:
        # Only leave the file on old_doc_mid if another delivery_unit on old_doc_mid still shares this certificate
        still_used = conn.execute(
            "SELECT COUNT(*) FROM delivery_units WHERE document_id = ? AND movement_id = ? AND (? IS NULL OR id != ?)",
            (doc_id, old_doc_mid, moving_unit_id, moving_unit_id),
        ).fetchone()[0]
        if still_used > 0:
            return
    changes: dict = {
        "movement_id": movement["id"],
        "rel_path": vault.relocate(doc["rel_path"], vault.folder_for(movement)),
    }
    if doc["doc_type"] == "Other":
        changes["doc_type"] = "COA"
    _update(conn, "documents", doc_id, changes)
    if old_doc_mid is not None:
        _touch(conn, old_doc_mid)


def _validate_unit_sample_date(sample_date: str | None) -> None:
    if sample_date and date.fromisoformat(sample_date) > today() + timedelta(days=1):
        raise HTTPException(422, "The sample date is in the future")


@app.get("/api/delivery-units/read/{document_id}")
def read_delivery_unit_coa(document_id: int, movement_id: int | None = None):
    """Read a COA/COQ/report file and propose vessel/barge name, volume, sample date, lab and specs."""
    t = today()
    with db.session() as conn:
        doc = _doc_or_404(conn, document_id)
        eff_mid = movement_id if movement_id is not None else doc["movement_id"]
        known: list[str] = []
        move_info = None
        if eff_mid is not None:
            mv = conn.execute("SELECT * FROM movements WHERE id = ?", (eff_mid,)).fetchone()
            if mv:
                move_info = dict(mv)
                u_rows = conn.execute(
                    "SELECT id, name, unit_type FROM delivery_units WHERE movement_id = ? ORDER BY sort_order, id",
                    (eff_mid,),
                ).fetchall()
                known.extend(r["name"] for r in u_rows if r["name"])
                known.extend(coa.split_transport_names(mv["transport"]))
        all_known = [r["name"] for r in conn.execute("SELECT DISTINCT name FROM delivery_units WHERE name IS NOT NULL")]
        for n in all_known:
            if n not in known:
                known.append(n)
        tank_ids = [r["id"] for r in conn.execute("SELECT id FROM tanks ORDER BY sort_order")]
        existing_units = [dict(r) for r in conn.execute(
            "SELECT * FROM delivery_units WHERE document_id = ? ORDER BY id", (document_id,))]
    text, sent, sender, problem = _coa_text(doc)
    proposed = coa.propose_unit(doc["filename"], text, tank_ids, t, sent=sent, sender=sender, known_units=known)
    if move_info and not proposed.get("unit_name"):
        cands = coa.split_transport_names(move_info.get("transport"))
        if len(cands) == 1:
            proposed["unit_name"] = cands[0]
    if move_info and move_info["movement_type"] in ("VESSEL", "BARGE") and not proposed.get("unit_name"):
        proposed["unit_type"] = move_info["movement_type"]
    return {
        "document": {k: doc[k] for k in ("id", "filename", "doc_type", "movement_id")},
        "movement_id": eff_mid,
        "existing_units": [
            {**u, "specs": json.loads(u["specs"] or "[]")}
            for u in existing_units
        ],
        "problem": problem,
        "catalog": coa.CATALOG,
        **proposed,
    }


@app.post("/api/movements/{movement_id}/units")
def create_delivery_unit(movement_id: int, payload: dict = Body(...)):
    payload = dict(payload)
    raw_specs = payload.pop("specs", None)
    multi_names = payload.pop("names", None)
    try:
        specs = coa.clean_specs(raw_specs or [])
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None

    with db.session() as conn:
        with _writing(conn):
            m = _movement_or_404(conn, movement_id)
            payload.setdefault("unit_type", "VESSEL" if m["movement_type"] == "VESSEL" else "BARGE")
            if multi_names and isinstance(multi_names, list):
                clean_list = [" ".join(str(x).split())[:80] for x in multi_names if str(x or "").strip()]
            else:
                clean_list = []
            if clean_list and "name" not in payload:
                payload["name"] = clean_list[0]
            values = clean("delivery_units", payload, required=("unit_type", "name"))
            values["name"] = " ".join(values["name"].split())[:80]
            if values.get("lab"):
                values["lab"] = " ".join(values["lab"].split())[:60]
            _validate_unit_sample_date(values.get("sample_date"))
            prev_joined = _joined_unit_names(conn, movement_id)
            _attach_unit_document(conn, values.get("document_id"), m)
            specs_str = json.dumps(specs, ensure_ascii=False)
            stamp = _stamp()

            if len(clean_list) >= 2:
                # Multi-barge composite COA: update matching hull names on this delivery and create any missing ones
                existing_by_name = {
                    r["name"].strip().upper(): r["id"]
                    for r in conn.execute("SELECT id, name FROM delivery_units WHERE movement_id = ?", (movement_id,))
                    if r["name"]
                }
                per_vol = round(values["volume_bbl"] / len(clean_list), 2) if values.get("volume_bbl") else None
                next_order = conn.execute(
                    "SELECT COALESCE(MAX(sort_order), 0) FROM delivery_units WHERE movement_id = ?",
                    (movement_id,),
                ).fetchone()[0]
                for idx, nm in enumerate(clean_list, start=1):
                    uid_existing = existing_by_name.get(nm.upper())
                    if uid_existing:
                        patch = {
                            "unit_type": values["unit_type"],
                            "sample_date": values.get("sample_date"),
                            "lab": values.get("lab"),
                            "document_id": values.get("document_id"),
                            "specs": specs_str,
                            **stamp,
                        }
                        if per_vol is not None:
                            patch["volume_bbl"] = per_vol
                        if values.get("notes"):
                            patch["notes"] = values["notes"]
                        _update(conn, "delivery_units", uid_existing, patch)
                    else:
                        _insert(conn, "delivery_units", {
                            "movement_id": movement_id,
                            "unit_type": values["unit_type"],
                            "name": nm,
                            "volume_bbl": per_vol,
                            "sample_date": values.get("sample_date"),
                            "lab": values.get("lab"),
                            "document_id": values.get("document_id"),
                            "notes": values.get("notes"),
                            "specs": specs_str,
                            "sort_order": next_order + idx,
                            **stamp,
                        })
            else:
                if "sort_order" not in values or values["sort_order"] is None:
                    values["sort_order"] = conn.execute(
                        "SELECT COALESCE(MAX(sort_order), 0) + 1 FROM delivery_units WHERE movement_id = ?",
                        (movement_id,),
                    ).fetchone()[0]
                values["movement_id"] = movement_id
                values["specs"] = specs_str
                values.update(stamp)
                _insert(conn, "delivery_units", values)

            _sync_movement_transport(conn, movement_id, prev_joined)
            _touch(conn, movement_id)
        return movement_detail(conn, movement_id)


@app.post("/api/movements/{movement_id}/units/from-transport")
def seed_units_from_transport(movement_id: int):
    """Create vessel/barge objects from the names already typed in the movement's Transport field."""
    with db.session() as conn:
        with _writing(conn):
            m = _movement_or_404(conn, movement_id)
            names = coa.split_transport_names(m.get("transport"))
            if not names:
                raise HTTPException(422, "Enter a vessel or barge name in Transport first (not TBN)")
            existing = {
                r["name"].strip().upper()
                for r in conn.execute("SELECT name FROM delivery_units WHERE movement_id = ?", (movement_id,))
                if r["name"]
            }
            to_add = [n for n in names if n.upper() not in existing]
            if not to_add:
                return movement_detail(conn, movement_id)

            ds = domain.load(conn)
            tank_bbl = sum(abs(domain.effective_bbl(l)) for l in ds.legs.get(movement_id, []))
            deal_bbls = [domain.deal_bbl(d) for d in ds.deals.get(movement_id, []) if domain.deal_bbl(d) is not None]
            total_bbl = tank_bbl if tank_bbl > 0 else (max(deal_bbls) if deal_bbls else None)
            per_unit_bbl = round(total_bbl / len(to_add), 2) if (not existing and total_bbl and len(to_add) >= 1) else None

            default_type = "VESSEL" if m["movement_type"] == "VESSEL" else "BARGE"
            next_order = conn.execute(
                "SELECT COALESCE(MAX(sort_order), 0) FROM delivery_units WHERE movement_id = ?",
                (movement_id,),
            ).fetchone()[0]
            prev_joined = _joined_unit_names(conn, movement_id)
            for idx, nm in enumerate(to_add, start=1):
                unit_type = "VESSEL" if re.search(r"\b(?:M/?T|M/?V)\b", nm, re.I) else default_type
                _insert(conn, "delivery_units", {
                    "movement_id": movement_id,
                    "unit_type": unit_type,
                    "name": nm[:80],
                    "volume_bbl": per_unit_bbl,
                    "specs": "[]",
                    "sort_order": next_order + idx,
                    **_stamp(),
                })
            _sync_movement_transport(conn, movement_id, prev_joined)
            _touch(conn, movement_id)
        return movement_detail(conn, movement_id)


@app.put("/api/delivery-units/{unit_id}")
def update_delivery_unit(unit_id: int, payload: dict = Body(...)):
    payload = dict(payload)
    was = payload.pop("_was", None)
    has_specs = "specs" in payload
    raw_specs = payload.pop("specs", None)
    specs_json = None
    if has_specs:
        try:
            specs_json = json.dumps(coa.clean_specs(raw_specs or []), ensure_ascii=False)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
    values = clean("delivery_units", payload)
    if "name" in values and values["name"] is not None:
        values["name"] = " ".join(values["name"].split())[:80]
    if "lab" in values and values["lab"] is not None:
        values["lab"] = " ".join(values["lab"].split())[:60]
    if "sample_date" in values:
        _validate_unit_sample_date(values["sample_date"])

    with db.session() as conn:
        with _writing(conn):
            row = _unit_or_404(conn, unit_id)
            old_mid = row["movement_id"]
            old_m = _movement_or_404(conn, old_mid)
            _guard("delivery_units", row, values, was, old_m)
            new_mid = values.get("movement_id", old_mid)
            moving = new_mid != old_mid
            target_m = _movement_or_404(conn, new_mid) if moving else old_m

            old_prev_joined = _joined_unit_names(conn, old_mid)
            new_prev_joined = _joined_unit_names(conn, new_mid) if moving else old_prev_joined

            if moving and "sort_order" not in values:
                values["sort_order"] = conn.execute(
                    "SELECT COALESCE(MAX(sort_order), 0) + 1 FROM delivery_units WHERE movement_id = ?",
                    (new_mid,),
                ).fetchone()[0]

            eff_doc_id = values["document_id"] if "document_id" in values else row["document_id"]
            if eff_doc_id is not None and (moving or "document_id" in values):
                _attach_unit_document(conn, eff_doc_id, target_m, moving_unit_id=unit_id)

            if specs_json is not None:
                values["specs"] = specs_json
            values.update(_stamp())
            _update(conn, "delivery_units", unit_id, values)
            _sync_movement_transport(conn, old_mid, old_prev_joined)
            _touch(conn, old_mid)
            if moving:
                _sync_movement_transport(conn, new_mid, new_prev_joined)
                _touch(conn, new_mid)
        return movement_detail(conn, new_mid)


@app.delete("/api/delivery-units/{unit_id}")
def delete_delivery_unit(unit_id: int):
    with db.session() as conn:
        with _writing(conn):
            row = _unit_or_404(conn, unit_id)
            mid = row["movement_id"]
            prev_joined = _joined_unit_names(conn, mid)
            conn.execute("DELETE FROM delivery_units WHERE id = ?", (unit_id,))
            _sync_movement_transport(conn, mid, prev_joined)
            _touch(conn, mid)
        return movement_detail(conn, mid)


@app.post("/api/movements/{movement_id}/units/order")
def order_delivery_units(movement_id: int, payload: dict = Body(...)):
    try:
        order = [int(x) for x in payload.get("order") or []]
    except (TypeError, ValueError):
        raise HTTPException(422, "'order', a list of unit ids, is required") from None
    with db.session() as conn:
        with _writing(conn):
            _movement_or_404(conn, movement_id)
            current = [r["id"] for r in conn.execute(
                "SELECT id FROM delivery_units WHERE movement_id = ? ORDER BY sort_order, id", (movement_id,))]
            if set(order) != set(current) or len(order) != len(current):
                raise HTTPException(409, "The units on this movement have changed. Look again, then reorder.")
            prev_joined = _joined_unit_names(conn, movement_id)
            for position, uid in enumerate(order, start=1):
                conn.execute("UPDATE delivery_units SET sort_order = ? WHERE id = ?", (position, uid))
            _sync_movement_transport(conn, movement_id, prev_joined)
            _touch(conn, movement_id)
        return movement_detail(conn, movement_id)


def _filter_unit_records(
    records: list[dict],
    q: str = "",
    counterparty: str = "",
    grade: str = "",
    side: str = "",
    unit_type: str = "",
    date_from: str = "",
    date_to: str = "",
    only_with_specs: bool = False,
) -> tuple[list[dict], str]:
    q_norm = q.strip().lower()
    cp_norm = counterparty.strip().lower()
    grade_norm = grade.strip().upper()
    side_norm = side.strip().upper()
    type_norm = unit_type.strip().upper()
    d_from = date_from.strip()[:10]
    d_to = date_to.strip()[:10]

    out = []
    for r in records:
        if only_with_specs and not r.get("specs"):
            continue
        if cp_norm and not any(cp_norm in c.lower() for c in r.get("counterparties", [])) and cp_norm not in (r.get("description") or "").lower():
            continue
        if grade_norm and grade_norm not in [g.upper() for g in r.get("grades", [])]:
            continue
        if side_norm and side_norm not in [s.upper() for s in r.get("sides", [])]:
            continue
        if type_norm and r.get("unit_type", "").upper() != type_norm:
            continue
        eff = r.get("effective_date") or r.get("move_date") or ""
        if d_from and eff < d_from:
            continue
        if d_to and eff > d_to:
            continue
        if q_norm:
            hay = " ".join([
                r.get("name") or "",
                r.get("counterparty") or "",
                r.get("move_code") or "",
                r.get("trade_number") or "",
                " ".join(r.get("term_stems") or []),
                r.get("grade") or "",
                r.get("location") or "",
                r.get("description") or "",
                r.get("lab") or "",
                r.get("notes") or "",
            ]).lower()
            if not all(tok in hay for tok in q_norm.split()):
                continue
        out.append(r)

    parts = []
    if counterparty.strip():
        parts.append(f"Counterparty: {counterparty.strip()}")
    if grade_norm:
        parts.append(f"Grade: {grade_norm}")
    if side_norm:
        parts.append(f"Side: {side_norm}")
    if type_norm:
        parts.append(f"Carrier: {type_norm}")
    if d_from or d_to:
        parts.append(f"Dates: {d_from or 'start'} to {d_to or 'latest'}")
    if q.strip():
        parts.append(f"Search: '{q.strip()}'")
    return out, " · ".join(parts)


@app.get("/api/delivery-units")
def query_delivery_units(
    q: str = "",
    counterparty: str = "",
    grade: str = "",
    side: str = "",
    unit_type: str = "",
    date_from: str = "",
    date_to: str = "",
    only_with_specs: bool = False,
):
    with db.session() as conn:
        ds = domain.load(conn)
    records = export_xlsx.domain_unit_records(ds)
    filtered, label = _filter_unit_records(
        records, q=q, counterparty=counterparty, grade=grade, side=side,
        unit_type=unit_type, date_from=date_from, date_to=date_to, only_with_specs=only_with_specs,
    )
    filtered.sort(key=lambda r: (r["effective_date"], r["move_date"], r["id"]), reverse=True)
    return {
        "units": filtered,
        "summary": coa.composite_summary(filtered),
        "filter_label": label,
    }


@app.get("/api/delivery-units/export")
def export_delivery_units_xlsx(
    q: str = "",
    counterparty: str = "",
    grade: str = "",
    side: str = "",
    unit_type: str = "",
    date_from: str = "",
    date_to: str = "",
    only_with_specs: bool = False,
):
    """Download an unlocked, analyst-ready Excel Cargo Quality Tracking Sheet for the matching vessels/barges."""
    t = today()
    with db.session() as conn:
        ds = domain.load(conn)
    records = export_xlsx.domain_unit_records(ds)
    filtered, label = _filter_unit_records(
        records, q=q, counterparty=counterparty, grade=grade, side=side,
        unit_type=unit_type, date_from=date_from, date_to=date_to, only_with_specs=only_with_specs,
    )
    summary = coa.composite_summary(filtered)
    xlsx_bytes = export_xlsx.build_quality_tracking_workbook(filtered, summary, filter_label=label)

    slug_src = counterparty.strip() or q.strip() or grade.strip() or "All_Deliveries"
    slug = re.sub(r"[^A-Za-z0-9]+", "_", slug_src).strip("_")[:32] or "Deliveries"
    filename = f"Quality_Tracking_{slug}_{t.isoformat()}.xlsx"
    return Response(
        content=xlsx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# --------------------------------------------------------------------------- reading emails

_parsed_mail: dict[str, mailread.Message] = {}  # by content hash; a dialog reads the same file several times


def _message_for(doc: dict) -> mailread.Message | None:
    """The parsed email behind a document, or None when the file type is not one that is read."""
    cached = _parsed_mail.get(doc["sha256"])
    if cached is not None:
        return cached
    try:
        path = vault.abs_path(doc["rel_path"])
    except ValueError:
        raise mailread.Unreadable("The document's path is outside the document vault.") from None
    if not path.exists():
        raise mailread.Unreadable("The file is not on this PC (OneDrive may not have downloaded it yet).")
    message = mailread.read(path)
    if message is None:
        return None
    if not message.is_mail:
        message.subject = Path(doc["filename"]).stem
    while len(_parsed_mail) >= 12:
        _parsed_mail.pop(next(iter(_parsed_mail)))
    _parsed_mail[doc["sha256"]] = message
    return message


def _movement_choice(value):
    if value in (None, "", "auto"):
        return None
    if value == "new":
        return "new"
    try:
        return int(value)
    except (TypeError, ValueError):
        raise HTTPException(422, f"Invalid movement {value!r}") from None


@app.get("/api/documents/{doc_id}/read")
def read_document(doc_id: int, movement_id: str | None = None, kind: str | None = None):
    """Read a filed email and say what it would change. Nothing is written."""
    choice = _movement_choice(movement_id)
    with db.session() as conn:
        doc = _doc_or_404(conn, doc_id)
        try:
            message = _message_for(doc)
        except mailread.Unreadable as exc:
            return {"readable": False, "reason": str(exc), "document": doc}
        if message is None:
            return {"readable": False, "reason": "Only .msg, .eml, .pdf and .txt files are read.", "document": doc}
        ds = domain.load(conn)
    p = intake.propose(message, ds, kind=kind, choice=choice, linked_id=doc["movement_id"], today=today())
    target = ds.movements.get(p.movement_id) if p.mode == "existing" else None
    doc_type = p.doc_type or doc["doc_type"]
    return {
        "readable": True,
        "document": doc,
        "kind": p.kind,
        "kinds": [[k, label] for k, label in intake.KIND_LABELS.items()],
        "mail": {
            "subject": message.subject,
            "from": " ".join(x for x in (message.sender_name, f"<{message.sender_email}>" if message.sender_email
                                         and message.sender_email != message.sender_name else "") if x),
            "sent": message.sent.isoformat(timespec="minutes") if message.sent else None,
            "attachments": [a.name for a in message.attachments],
            "is_mail": message.is_mail,
            "pages": message.pages,
        },
        "facts": p.facts,
        "doc_type": doc_type,
        "target": {
            "mode": p.mode,
            "movement_id": target["id"] if target else None,
            "move_code": target["move_code"] if target else None,
            "label": intake.movement_label(target) if target else None,
            "stage": target["stage"] if target else None,
            "reason": p.reason,
        },
        "candidates": p.candidates,
        "allow_new": p.allow_new,
        "new_movement": p.new_movement,
        "changes": [c.public() for c in p.changes],
        "notes": p.notes,
        # Already filed where it belongs and nothing to change: the dialog has nothing to ask.
        "nothing_to_do": bool(target and not p.changes and doc["movement_id"] == target["id"]
                              and doc["doc_type"] == doc_type),
    }


def _apply_operation(conn, movement_id: int, op: tuple) -> None:
    action = op[0]
    if action == "movement":
        _update(conn, "movements", movement_id, clean("movements", dict(op[1])))
    elif action == "deal_insert":
        payload = dict(op[1])
        values = _deal_defaults(clean("deal_legs", payload, required=("side",)), None, payload)
        values["movement_id"] = movement_id
        _insert(conn, "deal_legs", values)
    elif action == "deal_update":
        row = conn.execute("SELECT * FROM deal_legs WHERE id = ? AND movement_id = ?", (op[1], movement_id)).fetchone()
        if not row:
            raise HTTPException(409, "The deal leg changed while the email was open — read it again")
        payload = dict(op[2])
        _update(conn, "deal_legs", op[1], _deal_defaults(clean("deal_legs", payload), dict(row), payload))
    elif action == "leg_insert":
        values = clean("tank_legs", dict(op[1]), required=("tank_id",))
        _check_tank(conn, values["tank_id"])
        values["movement_id"] = movement_id
        _insert(conn, "tank_legs", values)
    elif action == "leg_update":
        cur = conn.execute("SELECT 1 FROM tank_legs WHERE id = ? AND movement_id = ?", (op[1], movement_id)).fetchone()
        if not cur:
            raise HTTPException(409, "The tank leg changed while the email was open — read it again")
        _update(conn, "tank_legs", op[1], clean("tank_legs", dict(op[2])))
    elif action == "leg_delete":
        conn.execute("DELETE FROM tank_legs WHERE id = ? AND movement_id = ?", (op[1], movement_id))
    else:  # pragma: no cover - guards against a new operation being added in intake.py only
        raise HTTPException(500, f"Unknown operation {action!r}")


@app.post("/api/documents/{doc_id}/apply")
def apply_document(doc_id: int, payload: dict = Body(...)):
    """File the email on a movement and apply the changes the user ticked (none = file only)."""
    choice = _movement_choice(payload.get("movement_id"))
    selected = {str(c) for c in (payload.get("changes") or [])}
    doc_type = payload.get("doc_type") or None
    if doc_type and not lists.allowed("doc_types", doc_type):
        raise HTTPException(422, f"Invalid doc_type {doc_type!r}")
    if choice is None:
        raise HTTPException(422, "Pick the movement this email belongs to")
    with db.session() as conn:
        doc = _doc_or_404(conn, doc_id)
        try:
            message = _message_for(doc)
        except mailread.Unreadable as exc:
            raise HTTPException(422, str(exc)) from None
        if message is None:
            raise HTTPException(422, "Only .msg, .eml, .pdf and .txt files are read")
        if isinstance(choice, int):
            _movement_or_404(conn, choice)
        ds = domain.load(conn)
        # Worked out again from the data as it is now; only the ids the user ticked are applied.
        p = intake.propose(message, ds, kind=payload.get("kind"), choice=choice, linked_id=doc["movement_id"],
                           today=today())
        applied = []
        with _writing(conn):
            if p.mode == "new":
                if not (p.allow_new and p.new_movement):
                    raise HTTPException(422, "This kind of email cannot create a movement")
                fields = {k: p.new_movement.get(k) for k in
                          ("move_date", "movement_type", "location", "description", "window_start", "window_end", "notes")}
                overrides = payload.get("new_movement") or {}
                fields.update({k: overrides[k] for k in ("move_date", "movement_type", "location", "description")
                               if k in overrides})
                fields["stage"] = "Booked"
                values = clean("movements", fields, required=("move_date", "movement_type", "location"))
                values["move_code"] = domain.next_move_code(conn, values["move_date"])
                movement_id = _insert(conn, "movements", values)
                todo = p.changes
            elif p.mode == "existing":
                movement_id = p.movement_id
                todo = [c for c in p.changes if c.id in selected]
            else:
                raise HTTPException(422, "Pick the movement this email belongs to")
            for change in todo:
                for op in change.ops:
                    _apply_operation(conn, movement_id, op)
                applied.append(change.label)
            movement = _movement_or_404(conn, movement_id)
            filing = {}
            if doc["movement_id"] != movement_id:
                filing["movement_id"] = movement_id
                filing["rel_path"] = vault.relocate(doc["rel_path"], vault.folder_for(movement))
            final_type = doc_type or p.doc_type
            if final_type and final_type != doc["doc_type"]:
                filing["doc_type"] = final_type
            _update(conn, "documents", doc_id, filing)
            for mid in {movement_id, doc["movement_id"]} - {None}:
                _touch(conn, mid)
        return {"movement_id": movement_id, "move_code": movement["move_code"], "created": p.mode == "new",
                "applied": applied, "filed": bool(filing), "movement": movement_detail(conn, movement_id)}


# --------------------------------------------------------------------------- backup / export / settings

@app.get("/api/backup/status")
def backup_status():
    return engine.status()


@app.post("/api/backup/now")
def backup_now():
    try:
        return engine.run("manual")
    except Exception as exc:
        raise HTTPException(500, f"Backup failed: {exc}") from None


@app.get("/api/backup/snapshots")
def backup_snapshots():
    return engine.list_snapshots()


@app.post("/api/backup/restore")
def backup_restore(payload: dict = Body(...)):
    result = engine.restore(str(payload.get("name") or ""))
    return {**result, "status": engine.status()}


@app.post("/api/export")
def export_now():
    try:
        path = export_xlsx.write_snapshot()
    except PermissionError as exc:
        raise HTTPException(423, str(exc)) from None
    return {"path": str(path)}


@app.post("/api/export/open")
def export_open():
    path = export_xlsx.export_path()
    if not path.exists():
        raise HTTPException(404, "No snapshot yet — export first")
    os.startfile(str(path))  # type: ignore[attr-defined]
    return {"ok": True}


@app.get("/api/export/download")
def export_download():
    """A fresh Excel snapshot as a download, for a browser on another PC."""
    try:
        path = export_xlsx.write_snapshot()
    except PermissionError as exc:
        raise HTTPException(423, str(exc)) from None
    return FileResponse(path, filename=path.name,
                        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


SECRET_SETTINGS = ("host_passcode_hash", "host_secret")


@app.get("/api/settings")
def get_settings():
    s = config.load_settings()
    sharing_now = on_network()
    reasons = []
    if Path(s["db_path"]).resolve() != db.active_path().resolve():
        reasons.append("use the new database path")
    if bool(s["host_enabled"]) != sharing_now:
        reasons.append("start sharing" if s["host_enabled"] else "stop sharing")
    elif sharing_now and getattr(app.state, "port", s["host_port"]) != s["host_port"]:
        reasons.append("use the new sharing port")
    return {
        **{k: v for k, v in s.items() if k not in SECRET_SETTINGS},
        "active_db_path": str(db.active_path()),
        "restart_required": bool(reasons),
        "restart_reasons": reasons,
        "detected_cloud_root": str(config.detect_cloud_root()),
        "app_home": str(config.app_home()),
        "host_passcode_set": bool(s["host_passcode_hash"]),
        "passcode_min": sharing.PASSCODE_MIN,
        "sharing_now": sharing_now,
        "share_error": getattr(app.state, "share_error", None),
        "host_pc": sharing.host_name(),
        "host_addresses": sharing.addresses(int(s["host_port"])),
    }


@app.put("/api/settings")
def put_settings(payload: dict = Body(...)):
    payload = {k: v for k, v in dict(payload).items() if k not in SECRET_SETTINGS}
    passcode = payload.pop("host_passcode", None)
    if passcode not in (None, ""):
        passcode = str(passcode).strip()
        if len(passcode) < sharing.PASSCODE_MIN:
            raise ValueError(f"The passcode needs at least {sharing.PASSCODE_MIN} characters")
        payload["host_passcode_hash"] = sharing.hash_passcode(passcode)  # also signs the other PC out
    config.save_settings(payload)
    return get_settings()


# --------------------------------------------------------------------------- frontend

@app.get("/")
def index():
    return FileResponse(STATIC_DIR / "index.html")


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
