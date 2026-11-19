"""Make the "HELM" shortcut (Atlas holding up the Centalion shield) on the Desktop and in the Start menu.

Run it again if the project folder is moved:   .venv\\Scripts\\python.exe make_shortcut.py

Shortcuts this script made under the program's earlier name are replaced, and one already pinned to the
taskbar is given the new icon where it sits (Windows keeps a pin's name until it is unpinned and pinned again).

Pin either shortcut to the taskbar. The shortcut carries the same taskbar identity that Edge gives the
tracker's window, so the open tracker sits on the pinned icon (clicking the pin switches to it) instead
of showing up as a second button. Windows only: uses the shell's own COM objects, nothing to install.
"""
from __future__ import annotations

import ctypes
import os
import sys
from ctypes import wintypes
from pathlib import Path

ROOT = Path(__file__).resolve().parent
NAME = "HELM"
FULL_NAME = "HELM - Hub for Logistics, Execution, and Movements"
EARLIER_NAMES = ("Fuel Oil Ops Tracker",)
ICON = ROOT / "static" / "img" / "helm.ico"
# Edge names an --app window after the page address without its port ("127.0.0.1_/") and the profile
# folder it runs in ("EdgeProfile", see run_tracker.pyw). Measured on Edge, on two different ports.
APP_ID = "MSEdge.127.0.0.1_/.EdgeProfile.Default"

VT_LPWSTR = 31
ole32, shell32 = ctypes.windll.ole32, ctypes.windll.shell32


class GUID(ctypes.Structure):
    _fields_ = [("a", wintypes.DWORD), ("b", wintypes.WORD), ("c", wintypes.WORD), ("d", ctypes.c_ubyte * 8)]

    def __init__(self, text: str):
        super().__init__()
        ole32.CLSIDFromString(ctypes.c_wchar_p(text), ctypes.byref(self))


class PROPERTYKEY(ctypes.Structure):
    _fields_ = [("fmtid", GUID), ("pid", wintypes.DWORD)]


class PROPVARIANT(ctypes.Structure):
    _fields_ = [("vt", ctypes.c_ushort), ("r1", ctypes.c_ushort), ("r2", ctypes.c_ushort), ("r3", ctypes.c_ushort),
                ("text", ctypes.c_wchar_p), ("unused", ctypes.c_void_p)]


CLSID_ShellLink = "{00021401-0000-0000-C000-000000000046}"
IID_IShellLinkW = "{000214F9-0000-0000-C000-000000000046}"
IID_IPersistFile = "{0000010B-0000-0000-C000-000000000046}"
IID_IPropertyStore = "{886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99}"
FOLDER_DESKTOP = "{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}"
FOLDER_PROGRAMS = "{A77F5D77-2E2B-44C3-A6A2-ABA601054A51}"
# IShellLinkW, IPropertyStore and IPersistFile methods, by their position in the interface
GET_PATH, SET_DESCRIPTION, SET_WORKDIR, GET_ARGS, SET_ARGS, GET_ICON, SET_ICON, SET_PATH = 3, 7, 9, 10, 11, 16, 17, 20
GET_VALUE, SET_VALUE, COMMIT = 5, 6, 7
LOAD, SAVE = 5, 6


def call(obj, index: int, *args):
    """Call method number `index` of a COM object; raises on failure."""
    vtable = ctypes.cast(ctypes.cast(obj, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))
    types = [ctypes.c_wchar_p if isinstance(a, str) else ctypes.c_int if isinstance(a, int) else ctypes.c_void_p for a in args]
    hr = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *types)(vtable[index])(obj, *args)
    if hr < 0:
        raise OSError(f"Windows refused step {index} (error 0x{hr & 0xFFFFFFFF:08X})")
    return hr


def interface(obj, iid: str) -> ctypes.c_void_p:
    out = ctypes.c_void_p()
    call(obj, 0, ctypes.byref(GUID(iid)), ctypes.byref(out))  # QueryInterface
    return out


def new_link() -> ctypes.c_void_p:
    link = ctypes.c_void_p()
    hr = ole32.CoCreateInstance(ctypes.byref(GUID(CLSID_ShellLink)), None, 1, ctypes.byref(GUID(IID_IShellLinkW)), ctypes.byref(link))
    if hr < 0:
        raise OSError(f"Could not create a shortcut (error 0x{hr & 0xFFFFFFFF:08X})")
    return link


def known_folder(folder_id: str) -> Path:
    path = ctypes.c_wchar_p()
    shell32.SHGetKnownFolderPath(ctypes.byref(GUID(folder_id)), 0, None, ctypes.byref(path))
    try:
        return Path(path.value)
    finally:
        ole32.CoTaskMemFree(path)


def app_id_key() -> PROPERTYKEY:
    return PROPERTYKEY(GUID("{9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3}"), 5)  # System.AppUserModel.ID


def write(lnk: Path) -> None:
    link = new_link()
    call(link, SET_PATH, str(ROOT / ".venv" / "Scripts" / "pythonw.exe"))
    call(link, SET_ARGS, f'"{ROOT / "run_tracker.pyw"}"')
    call(link, SET_WORKDIR, str(ROOT))
    call(link, SET_ICON, str(ICON), 0)
    call(link, SET_DESCRIPTION, FULL_NAME)
    store = interface(link, IID_IPropertyStore)
    key, value = app_id_key(), PROPVARIANT(vt=VT_LPWSTR, text=APP_ID)
    call(store, SET_VALUE, ctypes.byref(key), ctypes.byref(value))
    call(store, COMMIT)
    call(interface(link, IID_IPersistFile), SAVE, str(lnk), 1)


def read(lnk: Path) -> dict:
    """What a saved shortcut holds, read back from the file."""
    link = new_link()
    call(interface(link, IID_IPersistFile), LOAD, str(lnk), 0)
    target, args, icon = (ctypes.create_unicode_buffer(1024) for _ in range(3))
    index = ctypes.c_int()
    call(link, GET_PATH, target, 1024, None, 0)
    call(link, GET_ARGS, args, 1024)
    call(link, GET_ICON, icon, 1024, ctypes.byref(index))
    key, value = app_id_key(), PROPVARIANT()
    call(interface(link, IID_IPropertyStore), GET_VALUE, ctypes.byref(key), ctypes.byref(value))
    return {"target": target.value, "arguments": args.value, "icon": icon.value,
            "app_id": value.text if value.vt == VT_LPWSTR else None}


def is_ours(lnk: Path) -> bool:
    """True for a shortcut that starts this program (never touch anything else that happens to share the name)."""
    try:
        return lnk.is_file() and "run_tracker.pyw" in read(lnk)["arguments"]
    except OSError:
        return False


def make(lnk: Path) -> None:
    write(lnk)
    back = read(lnk)
    ok = back["app_id"] == APP_ID and Path(back["icon"]) == ICON and Path(back["target"]).name.lower() == "pythonw.exe"
    print(f"{'OK ' if ok else 'CHECK '} {lnk}\n     {back}")


def main() -> int:
    missing = [p for p in (ROOT / ".venv" / "Scripts" / "pythonw.exe", ROOT / "run_tracker.pyw", ICON) if not p.is_file()]
    if missing:
        print("Not found: " + ", ".join(str(p) for p in missing) + "\nRun run_tracker.bat once first, then this again.")
        return 1
    ole32.CoInitialize(None)
    for folder in (known_folder(FOLDER_DESKTOP), known_folder(FOLDER_PROGRAMS)):
        make(folder / f"{NAME}.lnk")
        for earlier in EARLIER_NAMES:
            old = folder / f"{earlier}.lnk"
            if is_ours(old):
                old.unlink()
                print(f"Removed {old}")
    pins = Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Internet Explorer" / "Quick Launch" / "User Pinned" / "TaskBar"
    pinned = [pins / f"{name}.lnk" for name in (NAME, *EARLIER_NAMES) if is_ours(pins / f"{name}.lnk")]
    for lnk in pinned:
        make(lnk)  # same file, new icon: the pin stays where it is
    if any(lnk.stem != NAME for lnk in pinned):
        print(f'\nThe taskbar pin has the new icon but keeps its old name. To rename it: unpin it, then pin "{NAME}".')
    print('\nTo pin: right-click the shortcut - "Show more options" - "Pin to taskbar" (or find it in Start and pin from there).')
    return 0


if __name__ == "__main__":
    sys.exit(main())
