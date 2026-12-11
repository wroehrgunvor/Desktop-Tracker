"""Document vault in <CloudRoot>/Documents. Only paths relative to the cloud root are stored."""
from __future__ import annotations

import ctypes
import email
import email.policy
import hashlib
import logging
import os
import re
import shutil
import struct
import subprocess
import sys
import time
import warnings
from pathlib import Path

from . import config
from .constants import FINAL_REPORT, INSPECTOR_UPDATE, LINKAGE_RE, T4_RE, TRADE_RE

log = logging.getLogger("tracker.vault")

UNASSIGNED = "_Unassigned"
INVALID_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
MAX_TEXT = 400_000


def cloud_root() -> Path:
    return Path(config.load_settings()["cloud_root"])


def abs_path(rel_path: str) -> Path:
    root = cloud_root().resolve()
    p = (root / rel_path).resolve()
    p.relative_to(root)  # raises ValueError if rel_path escapes the root
    return p


def sanitize(name: str, fallback="file") -> str:
    cleaned = INVALID_CHARS.sub("_", name).strip().rstrip(". ")
    return cleaned[:150] or fallback


def folder_for(movement: dict | None) -> str:
    if not movement:
        return f"Documents/{UNASSIGNED}"
    month = movement["move_date"][:7]
    linkage = LINKAGE_RE.findall(movement.get("linkage") or "")
    key = linkage[0] if linkage else (movement.get("move_code") or f"MOVE-{movement['id']}")
    return f"Documents/{month}/{sanitize(key)}"


def folder_for_month_end(month: str) -> str:
    return f"Documents/{sanitize(month)}/Month-End"


def guess_doc_type(filename: str) -> str:
    n = filename.upper()
    rules = [
        # Inspectors reply on the nomination's own subject ("**FINAL REPORT** T4 Nom KME-...",
        # "003-26-00276 UPDATE: Barge Load Nomination"), so their rules sit ahead of the nomination rule.
        (r"\bFINAL[ _-]*(INSPECTION[ _-]*)?REP(O?R)?T\b", FINAL_REPORT),  # also "FINAL REPRT", as one PDF is named
        (r"\bMONTH[ _-]*END\b|\bEOM\b|\bEND(ING)?[ _-]*GAUGE", "Month-End Gauge"),
        (r"\bRECON(CIL(IATION)?)?\b|\bINVENTORY[ _-]*(REPORT|STAT(EMENT)?)\b", "Reconciliation"),
        (r"\bCOQ\b|CERT(IFICATE)?[ _-]*OF[ _-]*QUAL", "COQ"),
        (r"\bCOA\b|CERT(IFICATE)?[ _-]*OF[ _-]*ANAL", "COA"),
        (r"\bB/?L\b|\bBOL\b|BILL[ _-]*OF[ _-]*LADING", "BOL"),
        (r"\bNOR\b|\bSOF\b|STATEMENT[ _-]*OF[ _-]*FACTS|NOTICE[ _-]*OF[ _-]*READINESS", "NOR/SOF"),
        (r"\bUPDATE\b|\bUNCONFIRMED\b|\bPRELIM(INARY)?\b", INSPECTOR_UPDATE),
        (r"\bT4\b|\bNOM(INATION)?\b|KM[EI]-", "Nomination/T4"),
        (r"\bRECAP\b|\bCONFIRM(ATION)?\b", "Recap"),
        (r"\bINV(OICE)?\b", "Invoice"),
    ]
    stem = re.sub(r"[_.]", " ", n)
    for pattern, kind in rules:
        if re.search(pattern, stem):
            return kind
    return "Other"


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def staging_dir() -> Path:
    p = config.app_home() / "staging"
    p.mkdir(parents=True, exist_ok=True)
    return p


def unique_target(folder: Path, filename: str) -> Path:
    stem, suffix = os.path.splitext(sanitize(filename))
    candidate = folder / f"{stem}{suffix}"
    n = 2
    while candidate.exists():
        candidate = folder / f"{stem} ({n}){suffix}"
        n += 1
    return candidate


def place_file(src: Path, rel_folder: str, filename: str) -> str:
    """Copy into the vault via a .partial file so OneDrive never syncs half-written files."""
    folder = cloud_root() / rel_folder
    folder.mkdir(parents=True, exist_ok=True)
    target = unique_target(folder, filename)
    partial = target.with_name(target.name + ".partial")
    shutil.copyfile(src, partial)
    os.replace(partial, target)
    return target.relative_to(cloud_root()).as_posix()


def relocate(rel_path: str, rel_folder: str) -> str:
    root = cloud_root().resolve()
    current = abs_path(rel_path)
    folder = (root / rel_folder).resolve()
    if current.parent == folder or not current.exists():
        return rel_path
    folder.mkdir(parents=True, exist_ok=True)
    target = unique_target(folder, current.name)
    for attempt in range(3):
        try:
            # Use atomic os.replace rather than shutil.move: on Windows, when a PDF/email is open in
            # Acrobat/Outlook or scanned by OneDrive, shutil.move falls back to copying a duplicate file
            # into `target` and then failing on os.unlink(src) with WinError 32.
            os.replace(current, target)
            _remove_empty_parents(current.parent)
            return target.relative_to(root).as_posix()
        except PermissionError:
            if attempt < 2:
                time.sleep(0.08 * (attempt + 1))
    log.info("Document %s is open in another process; keeping at current vault path", rel_path)
    return rel_path


def remove_file(rel_path: str) -> None:
    try:
        p = abs_path(rel_path)
    except ValueError:
        return
    if not p.exists():
        return
    for attempt in range(3):
        try:
            p.unlink()
            _remove_empty_parents(p.parent)
            return
        except PermissionError:
            if attempt < 2:
                time.sleep(0.08 * (attempt + 1))
    log.warning("Could not delete %s from disk (file is open in another process)", rel_path)


def _remove_empty_parents(folder: Path) -> None:
    docs_root = (cloud_root() / "Documents").resolve()
    folder = folder.resolve()
    while folder != docs_root and docs_root in folder.parents:
        try:
            folder.rmdir()
        except OSError:
            return
        folder = folder.parent


def open_native(rel_path: str) -> None:
    if config.is_server_mode() or sys.platform != "win32":
        raise OSError("Native desktop file open is only available on a local Windows PC")
    p = abs_path(rel_path)
    if not p.exists():
        raise FileNotFoundError(f"File is not available locally: {p}")
    os.startfile(str(p))  # type: ignore[attr-defined]


def reveal(rel_path: str) -> None:
    if config.is_server_mode() or sys.platform != "win32":
        raise OSError("Explorer folder reveal is only available on a local Windows PC")
    p = abs_path(rel_path)
    subprocess.Popen(["explorer", "/select,", str(p)])


def _build_dropfiles_bytes(paths: list[Path]) -> bytes:
    """Build a Windows CF_HDROP DROPFILES payload (UTF-16LE, double-null terminated)."""
    header = struct.pack("<Iiiii", 20, 0, 0, 0, 1)  # pFiles=20, pt=(0,0), fNC=0, fWide=1 (Unicode)
    encoded = b"\x00\x00".join(str(p.resolve()).encode("utf-16le") for p in paths) + b"\x00\x00\x00\x00"
    return header + encoded


def _win32_set_clipboard_files(paths: list[Path]) -> None:
    """Place file path(s) onto the Windows clipboard as CF_HDROP + Preferred DropEffect (Copy),
    matching Explorer Ctrl+C so Ctrl+V attaches the file directly in Outlook."""
    if sys.platform != "win32":
        raise OSError("Windows file clipboard is only supported on Windows")
    from ctypes import wintypes

    CF_HDROP = 15
    GMEM_MOVEABLE = 0x0002
    GMEM_ZEROINIT = 0x0040
    DROPEFFECT_COPY = 1

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32 = ctypes.WinDLL("user32", use_last_error=True)

    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = wintypes.LPVOID
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalUnlock.restype = wintypes.BOOL
    kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalFree.restype = wintypes.HGLOBAL

    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.EmptyClipboard.argtypes = []
    user32.EmptyClipboard.restype = wintypes.BOOL
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    user32.SetClipboardData.restype = wintypes.HANDLE
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = wintypes.BOOL
    user32.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
    user32.RegisterClipboardFormatW.restype = wintypes.UINT

    def alloc_global(payload: bytes) -> wintypes.HGLOBAL:
        hmem = kernel32.GlobalAlloc(GMEM_MOVEABLE | GMEM_ZEROINIT, len(payload))
        if not hmem:
            raise ctypes.WinError(ctypes.get_last_error())
        ptr = kernel32.GlobalLock(hmem)
        if not ptr:
            err = ctypes.get_last_error()
            kernel32.GlobalFree(hmem)
            raise ctypes.WinError(err)
        try:
            ctypes.memmove(ptr, payload, len(payload))
        finally:
            kernel32.GlobalUnlock(hmem)
        return hmem

    drop_bytes = _build_dropfiles_bytes(paths)
    effect_bytes = struct.pack("<I", DROPEFFECT_COPY)

    opened = False
    for attempt in range(8):
        if user32.OpenClipboard(None):
            opened = True
            break
        time.sleep(0.025 * (attempt + 1))
    if not opened:
        raise ctypes.WinError(ctypes.get_last_error())

    try:
        if not user32.EmptyClipboard():
            raise ctypes.WinError(ctypes.get_last_error())

        h_drop = alloc_global(drop_bytes)
        if not user32.SetClipboardData(CF_HDROP, h_drop):
            err = ctypes.get_last_error()
            kernel32.GlobalFree(h_drop)
            raise ctypes.WinError(err)

        cf_effect = user32.RegisterClipboardFormatW("Preferred DropEffect")
        if cf_effect:
            h_eff = alloc_global(effect_bytes)
            if not user32.SetClipboardData(cf_effect, h_eff):
                kernel32.GlobalFree(h_eff)
    finally:
        user32.CloseClipboard()


_clipboard_writer = _win32_set_clipboard_files


def copy_file_to_clipboard(rel_path: str, filename: str | None = None) -> Path:
    """Copy a vault file onto the host PC's Windows clipboard so Ctrl+V pastes it into Outlook."""
    if config.is_server_mode():
        raise OSError("Direct Windows clipboard copy is only available in local desktop mode")
    p = abs_path(rel_path)
    if not p.is_file():
        raise FileNotFoundError("The file is not on the host PC (OneDrive may not have downloaded it yet)")
    target = p
    if filename:
        wanted = sanitize(filename)
        if wanted and p.name != wanted:
            clip_dir = staging_dir() / "clipboard"
            clip_dir.mkdir(parents=True, exist_ok=True)
            staged = clip_dir / wanted
            shutil.copy2(p, staged)
            target = staged
    _clipboard_writer([target])
    return target


# --------------------------------------------------------------------------- text & matching

def extract_text(path: Path) -> str:
    suffix = path.suffix.lower()
    try:
        if suffix == ".eml":
            with open(path, "rb") as f:
                msg = email.message_from_binary_file(f, policy=email.policy.default)
            parts = [str(msg.get("subject", ""))]
            for part in msg.walk():
                if part.get_content_type() in ("text/plain", "text/html"):
                    try:
                        parts.append(part.get_content())
                    except (LookupError, ValueError):
                        pass
                fn = part.get_filename()
                if fn:
                    parts.append(fn)
            return "\n".join(parts)[:MAX_TEXT]
        if suffix == ".msg":
            raw = path.read_bytes()[:4_000_000]
            # Outlook .msg stores most properties as UTF-16LE strings inside an OLE container.
            return (raw.decode("utf-16le", errors="ignore") + "\n" + raw.decode("latin-1", errors="ignore"))[:MAX_TEXT]
        if suffix in (".xlsx", ".xlsm"):
            import openpyxl
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
            out = []
            for ws in wb.worksheets:
                for row in ws.iter_rows(values_only=True):
                    out.extend(str(v) for v in row if v is not None)
                    if sum(len(s) for s in out) > MAX_TEXT:
                        break
            wb.close()
            return "\n".join(out)[:MAX_TEXT]
        if suffix == ".pdf":
            try:
                from pypdf import PdfReader
            except ImportError:
                return path.read_bytes()[:MAX_TEXT].decode("latin-1", errors="ignore")
            reader = PdfReader(str(path))
            out = []
            for page in reader.pages[:20]:
                out.append(page.extract_text() or "")
            return "\n".join(out)[:MAX_TEXT]
        if suffix in (".txt", ".csv"):
            return path.read_text(errors="ignore")[:MAX_TEXT]
    except Exception:
        return ""
    return ""


def find_keys(text: str) -> dict[str, set[str]]:
    up = text.upper().replace("_", "-")
    return {
        "linkage": set(LINKAGE_RE.findall(up)),
        "t4": {re.sub(r"\s+", " ", t).strip() for t in T4_RE.findall(up)},
        "trade": {t.rstrip(".") for t in TRADE_RE.findall(up)},
    }


def build_index(ds) -> dict[str, dict[str, set[int]]]:
    idx = {"linkage": {}, "t4": {}, "trade": {}}
    for m in ds.movements.values():
        for k in LINKAGE_RE.findall((m.get("linkage") or "").upper()):
            idx["linkage"].setdefault(k, set()).add(m["id"])
        for k in T4_RE.findall((m.get("t4_number") or "").upper().replace("_", "-")):
            idx["t4"].setdefault(re.sub(r"\s+", " ", k).strip(), set()).add(m["id"])
        for d in ds.deals.get(m["id"], []):
            if d.get("trade_number"):
                idx["trade"].setdefault(d["trade_number"].upper(), set()).add(m["id"])
    return idx


KEY_WEIGHT = {"linkage": 3, "t4": 2, "trade": 2}


def match_document(doc: dict, ds, index) -> dict:
    keys = find_keys(doc["filename"])
    source = "filename"
    if not any(keys.values()):
        try:
            text = extract_text(abs_path(doc["rel_path"]))
        except ValueError:
            text = ""
        keys = find_keys(text)
        source = "content"
    scores: dict[int, dict] = {}
    for kind, values in keys.items():
        for v in values:
            for mid in index[kind].get(v, ()):
                s = scores.setdefault(mid, {"movement_id": mid, "score": 0, "hits": []})
                s["score"] += KEY_WEIGHT[kind]
                s["hits"].append(f"{kind}: {v}")
    ranked = sorted(scores.values(), key=lambda s: -s["score"])
    for r in ranked:
        m = ds.movements[r["movement_id"]]
        r.update(move_code=m["move_code"], move_date=m["move_date"], description=m.get("description"))
    return {
        "document_id": doc["id"],
        "filename": doc["filename"],
        "source": source,
        "keys": {k: sorted(v) for k, v in keys.items()},
        "candidates": ranked[:5],
        "suggested_doc_type": guess_doc_type(doc["filename"]),
    }
