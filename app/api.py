"""HTTP API + static frontend."""
from __future__ import annotations

import hashlib
import json
import logging
import os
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

from . import coa, config, db, domain, export_xlsx, intake, lists, mailread, sharing, vault
from .backup import BackupEngine
from .constants import (
    API_MAX, API_MIN, SIDES, STAGES, UNITS, api_from_sg, bbl_per_mt, default_bbl_per_unit, linkage_list, parse_term,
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
    """Things that act on the host PC itself: its settings, its backups, opening files on its screen."""
    return (path == "/api/settings"
            or path.startswith(("/api/backup/restore", "/api/backup/snapshots", "/api/host/", "/api/tanks/",
                                "/api/lists/"))
            or path == "/api/export/open" or path.endswith(("/open", "/reveal")))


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
        if not path.startswith(NO_DIRTY_PREFIXES) and not path.endswith(("/open", "/reveal")):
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
        "term_stem": ("upper", None, True),
        "term_lifting_no": ("int", None, True),
        "notes": ("text", None, True),
        "api_gravity": ("float", None, True),
        "api_slider": ("bool", None, False),
        "visc_slider": ("bool", None, False),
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
    "is_platts_window": "the Platts window flag", "term_stem": "the term contract #",
    "term_lifting_no": "the lifting #", "tank_id": "the tank", "planned_bbl": "the planned volume",
    "bol_bbl": "the BOL volume", "actual_bbl": "the actual volume", "measured_sg": "the SG",
    "api_gravity": "the API gravity", "api_slider": "the API slider box", "visc_slider": "the viscosity slider box",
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
    return {
        "today": t.isoformat(),
        "movements": [domain.movement_summary(ds, m, warnings.get(m["id"], [])) for m in ds.movements.values()],
        "tanks": domain.tank_strip(ds, proj, t),
        "eod": eod,
        "unassigned_docs": len(ds.unassigned_docs),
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


def movement_detail(conn, movement_id: int) -> dict:
    _movement_or_404(conn, movement_id)
    t = today()
    ds = domain.load(conn)
    warnings, proj = domain.analyze(ds, t, config.load_settings())
    m = ds.movements[movement_id]
    out = domain.movement_summary(ds, m, warnings.get(movement_id, []))
    out["documents"] = ds.docs.get(movement_id, [])
    out["checklist"] = domain.stage_checklist(ds, m)
    out["stage_gaps"] = domain.stage_gaps(ds, m)
    out["reminders"] = domain.incoterm_reminders(ds, m)
    out["position"] = domain.deal_position(ds, movement_id)
    out["provisional"] = domain.suggest_provisional_leg(ds, m, proj)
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
                row = {k: d[k] for k in d.keys() if k not in ("id", "movement_id", "trade_number", "term_lifting_no")}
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
        values["term_stem"], values["term_lifting_no"] = stem, lifting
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
    values = clean("deal_legs", payload)
    with db.session() as conn:
        with _writing(conn):
            row = conn.execute("SELECT * FROM deal_legs WHERE id = ?", (deal_id,)).fetchone()
            if not row:
                raise HTTPException(404, f"Deal leg {deal_id} not found")
            _guard("deal_legs", row, values, was, _movement_or_404(conn, row["movement_id"]))
            values = _deal_defaults(values, dict(row), payload)
            _update(conn, "deal_legs", deal_id, values)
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


@app.get("/api/terms")
def terms(month: str | None = None):
    """Term contracts with their liftings, and for one month (this month unless given as YYYY-MM) lifted vs. volume."""
    if month is None:
        month = today().isoformat()[:7]
    try:
        date.fromisoformat(f"{month}-01")
    except ValueError:
        raise HTTPException(422, f"Not a month: {month!r} (use YYYY-MM)") from None
    with db.session() as conn:
        ds = domain.load(conn)
    return domain.term_summary(ds, month)


@app.put("/api/terms/{term_stem}")
def set_term_volume(term_stem: str, payload: dict = Body(...)):
    """Set what a term contract commits to each month; a blank quantity clears it."""
    stem = term_stem.strip().upper()
    unit = str(payload.get("monthly_unit") or "KB").upper()
    if unit not in UNITS:
        raise HTTPException(422, f"The unit is one of {', '.join(UNITS)}")
    raw = payload.get("monthly_qty")
    qty = None
    if raw not in (None, ""):
        try:
            qty = float(str(raw).replace(",", ""))
        except ValueError:
            raise HTTPException(422, "The monthly volume is not a number") from None
        if isinstance(raw, bool) or not 0 < qty < float("inf"):
            raise HTTPException(422, "The monthly volume must be more than zero")
    with db.session() as conn:
        with _writing(conn):
            if not conn.execute("SELECT 1 FROM deal_legs WHERE term_stem = ?", (stem,)).fetchone():
                raise HTTPException(404, f"No term contract {stem}")
            if qty is None:
                conn.execute("DELETE FROM term_contracts WHERE term_stem = ?", (stem,))
            else:
                conn.execute(
                    "INSERT INTO term_contracts (term_stem, monthly_qty, monthly_unit) VALUES (?, ?, ?) "
                    "ON CONFLICT(term_stem) DO UPDATE SET monthly_qty = excluded.monthly_qty, "
                    "monthly_unit = excluded.monthly_unit", (stem, qty, unit))
    return {"term_stem": stem, "monthly_qty": qty, "monthly_unit": unit if qty is not None else None}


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
            for mid in {doc["movement_id"], values.get("movement_id")} - {None}:
                _touch(conn, mid)
        return _doc_or_404(conn, doc_id)


@app.delete("/api/documents/{doc_id}")
def delete_document(doc_id: int):
    with db.session() as conn:
        doc = _doc_or_404(conn, doc_id)
        with conn:
            conn.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
            conn.execute("DELETE FROM coas WHERE document_id = ?", (doc_id,))
            if doc["movement_id"]:
                _touch(conn, doc["movement_id"])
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


@app.get("/api/coas")
def list_coas():
    """Every filed certificate (newest first), the latest one per tank, and COA files still to be filed."""
    t = today()
    with db.session() as conn:
        ds = domain.load(conn)
        rows = [dict(r) for r in conn.execute(
            "SELECT c.*, d.filename, d.doc_type, d.movement_id, d.added_at FROM coas c "
            "JOIN documents d ON d.id = c.document_id ORDER BY c.sample_date DESC, c.id DESC")]
        waiting = [dict(r) for r in conn.execute(
            f"SELECT id, filename, doc_type, movement_id, added_at FROM documents WHERE doc_type IN {db._in(coa.COA_DOC_TYPES)} "
            "AND id NOT IN (SELECT document_id FROM coas) ORDER BY added_at DESC, id DESC")]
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
    return {
        "today": t.isoformat(),
        "catalog": coa.CATALOG,
        "tanks": [{"id": tk["id"], "grade": tk["grade"], "latest": latest.get(tk["id"]), "count": counts.get(tk["id"], 0)}
                  for tk in ds.tanks],
        "coas": coas,
        "waiting": waiting,
    }


@app.get("/api/coas/read/{document_id}")
def read_coa(document_id: int):
    """What the file says: tank, date and specs for the user to check. Nothing is written."""
    t = today()
    with db.session() as conn:
        doc = _doc_or_404(conn, document_id)
        existing = conn.execute("SELECT * FROM coas WHERE document_id = ?", (document_id,)).fetchone()
        tank_ids = [r["id"] for r in conn.execute("SELECT id FROM tanks ORDER BY sort_order")]
    text, sent, sender, problem = _coa_text(doc)
    return {
        "document": {k: doc[k] for k in ("id", "filename", "doc_type", "movement_id")},
        "existing": _coa_view(dict(existing), t) if existing else None,
        "problem": problem,
        "catalog": coa.CATALOG,
        **coa.propose(doc["filename"], text, tank_ids, t, sent, sender),
    }


@app.post("/api/coas")
def save_coa(payload: dict = Body(...)):
    """File a document as a tank's certificate (or change one already filed): tank, date, lab, specs."""
    try:
        document_id = int(payload.get("document_id"))
    except (TypeError, ValueError):
        raise HTTPException(422, "document_id is required") from None
    tank_id = payload.get("tank_id") or None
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
            existing = conn.execute("SELECT id FROM coas WHERE document_id = ?", (document_id,)).fetchone()
            if existing:
                _update(conn, "coas", existing["id"], values)
                coa_id = existing["id"]
            else:
                coa_id = _insert(conn, "coas", {"document_id": document_id, **values})
            if doc["movement_id"] is None:
                # Not on a movement: keep it with the tank's other certificates instead of _Unassigned.
                # (A document that is on a movement stays where it is, with the type it has there: an
                # inspector's final report can carry the quality results and still be the final report.)
                changes = {"rel_path": vault.relocate(doc["rel_path"], _coa_folder(tank_id))}
                if doc["doc_type"] not in coa.COA_DOC_TYPES:
                    changes["doc_type"] = "COA"
                _update(conn, "documents", document_id, changes)
        row = conn.execute("SELECT c.*, d.filename, d.doc_type, d.movement_id, d.added_at FROM coas c "
                           "JOIN documents d ON d.id = c.document_id WHERE c.id = ?", (coa_id,)).fetchone()
        return _coa_view(dict(row), today())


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
