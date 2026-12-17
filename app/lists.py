"""The drop-down lists the desk can add to in Settings: locations, inspection companies, movement types,
grades, incoterms and document types.

The built-in entries stay in constants.py and can never be removed. What the desk adds is kept in the
list_entries table, so it is backed up and shared with the database. Stages, deal sides and units are not
here: the program's own rules depend on them.
"""
from __future__ import annotations

import sqlite3

from . import db
from .constants import (
    DOC_TYPES, GRADES, INCOTERMS, INSPECTORS, LOCATIONS, MOVEMENT_TYPES,
    inspector_list, location_list,
)

# name: (what one entry is called, built-in entries, table and column that use it, what a row there is called)
LISTS = {
    "locations": ("location", LOCATIONS, "movements", "location", "movement"),
    "inspectors": ("inspection company", INSPECTORS, "movements", "inspector", "movement"),
    "movement_types": ("movement type", MOVEMENT_TYPES, "movements", "movement_type", "movement"),
    "grades": ("grade", GRADES, "deal_legs", "grade", "deal leg"),
    "incoterms": ("incoterm", INCOTERMS, "deal_legs", "incoterm", "deal leg"),
    "doc_types": ("document type", DOC_TYPES, "documents", "doc_type", "document"),
}
MULTI_LISTS = {"locations": location_list, "inspectors": inspector_list}
KEEPS_CASE = ("doc_types",)  # every other list is stored in capitals, like its built-in entries
MAX_LENGTH = 30


def added(conn) -> dict[str, list[str]]:
    """What the desk has added to each list, in the order it was added."""
    out = {name: [] for name in LISTS}
    try:
        rows = conn.execute("SELECT list, value FROM list_entries ORDER BY rowid").fetchall()
    except sqlite3.OperationalError:  # a database from before the lists could be added to
        return out
    for name, value in rows:
        if name in out and value not in LISTS[name][1]:
            out[name].append(value)
    return out


def values(conn, name: str) -> list[str]:
    """A list as the drop-downs show it: the built-in entries, then the added ones."""
    return list(LISTS[name][1]) + added(conn)[name]


def allowed(name: str, value: str) -> bool:
    """True when `value` is an entry of the list, built in or added."""
    if value in LISTS[name][1]:
        return True
    with db.session() as conn:
        return value in added(conn)[name]


def _spec(name: str):
    if name not in LISTS:
        raise LookupError(f"There is no list called '{name}'")
    return LISTS[name]


def add(conn, name: str, raw) -> str:
    """Add an entry to a list and return it as stored. Blanks and entries already there are refused."""
    label, built_in, *_ = _spec(name)
    value = " ".join(str(raw or "").split())
    if name not in KEEPS_CASE:
        value = value.upper()
    if not value:
        raise ValueError(f"Type the name of the {label} to add")
    if len(value) > MAX_LENGTH:
        raise ValueError(f"Keep the name to {MAX_LENGTH} characters or fewer")
    same = next((v for v in values(conn, name) if v.casefold() == value.casefold()), None)
    if same is not None:
        raise ValueError(f"{same} is already in the list")
    conn.execute("INSERT INTO list_entries (list, value) VALUES (?, ?)", (name, value))
    return value


def remove(conn, name: str, value) -> None:
    """Take an added entry off a list. Built-in entries, and entries something still uses, stay."""
    label, built_in, table, column, row_word = _spec(name)
    value = str(value or "")
    if value in built_in:
        raise ValueError(f"{value} is built in and cannot be removed")
    if value not in added(conn)[name]:
        raise LookupError(f"{value or 'That'} is not in the list")
    if name in MULTI_LISTS:
        splitter = MULTI_LISTS[name]
        rows = conn.execute(f"SELECT {column} FROM {table} WHERE {column} IS NOT NULL").fetchall()
        used = sum(1 for (cell,) in rows if value in splitter(cell))
    else:
        used = conn.execute(f"SELECT COUNT(*) FROM {table} WHERE {column} = ?", (value,)).fetchone()[0]
    if used:
        raise ValueError(f"{value} is used by {used} {row_word}{'' if used == 1 else 's'} — "
                         f"change {'it' if used == 1 else 'them'} to another {label} first")
    conn.execute("DELETE FROM list_entries WHERE list = ? AND value = ?", (name, value))
