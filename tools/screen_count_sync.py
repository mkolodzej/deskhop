#!/usr/bin/env python3
"""Dynamic Windows monitor-count sync helper for DeskHop (Option A).

Runs completely without Administrator privileges:
- Uses only Python standard library + Win32 ctypes (no pip packages, no Zadig).
- Opens DeskHop's Vendor-Defined HID collection (Usage Page 0xFF00, Usage 0x10)
  on VID 0x1209 / PID 0xC000, which Windows exposes to standard non-admin users.
- Sends a RAM-only SET_SCREEN_COUNT_MSG (type 26) output report via
  HidD_SetOutputReport (Control EP0 SET_REPORT).
- Listens for WM_DISPLAYCHANGE, WM_DEVICECHANGE (HID arrival/removal), and
  WM_POWERBROADCAST (resume from sleep) via a hidden top-level Win32 window at
  ~0% idle CPU.
- Optional per-user login startup via HKCU\\...\\Run (no UAC / admin required).
"""

from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
import winreg
from dataclasses import dataclass
from typing import List, Optional, Tuple

if sys.platform != "win32":
    raise SystemExit("screen_count_sync.py is a Windows-only helper.")

# ---------------------------------------------------------------------------
# DeskHop USB HID protocol constants (must match firmware)
# ---------------------------------------------------------------------------
DESKHOP_VID = 0x1209
DESKHOP_PID = 0xC000
VENDOR_USAGE_PAGE = 0xFF00
VENDOR_USAGE = 0x10
REPORT_ID_VENDOR = 6

START1 = 0xAA
START2 = 0x55
SET_SCREEN_COUNT_MSG = 26
MIN_SCREEN_COUNT = 1
MAX_SCREEN_COUNT = 16

RUN_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_REG_NAME = "DeskHopScreenCountSync"
MUTEX_NAME = "Local\\DeskHopScreenCountSync"
WINDOW_TITLE = "DeskHopScreenCountSync_HiddenWindow"
LOG_MAX_BYTES = 65536
LOG_KEEP_BYTES = 32768

# ---------------------------------------------------------------------------
# Win32 / SetupAPI / HID ctypes definitions (explicit 64-bit safe signatures)
# ---------------------------------------------------------------------------
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
user32 = ctypes.WinDLL("user32", use_last_error=True)
setupapi = ctypes.WinDLL("setupapi", use_last_error=True)
hid = ctypes.WinDLL("hid", use_last_error=True)

ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32
LRESULT = ctypes.c_int64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_int32
HDEVINFO = ctypes.c_void_p
HANDLE = wintypes.HANDLE
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
FILE_SHARE_READ = 0x00000001
FILE_SHARE_WRITE = 0x00000002
OPEN_EXISTING = 3
SYNCHRONIZE = 0x00100000
ERROR_ALREADY_EXISTS = 183

DIGCF_PRESENT = 0x00000002
DIGCF_DEVICEINTERFACE = 0x00000010
ERROR_NO_MORE_ITEMS = 259

HIDP_STATUS_SUCCESS = 0x00110000

WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_TIMER = 0x0113
WM_DISPLAYCHANGE = 0x007E
WM_POWERBROADCAST = 0x0218
WM_DEVICECHANGE = 0x0219

DBT_DEVICEARRIVAL = 0x8000
DBT_DEVICEREMOVECOMPLETE = 0x8004
DBT_DEVNODES_CHANGED = 0x0007
DBT_DEVTYP_DEVICEINTERFACE = 0x00000005
DEVICE_NOTIFY_WINDOW_HANDLE = 0x00000000

PBT_APMRESUMEAUTOMATIC = 0x0012
PBT_APMRESUMESUSPEND = 0x0007

TIMER_DEBOUNCE_ID = 1
TIMER_RETRY_ID = 2
TIMER_POLL_ID = 3
DEBOUNCE_MS = 350
RESUME_DEBOUNCE_MS = 1000
RETRY_MS = 10000
POLL_MS = 3000


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class SP_DEVICE_INTERFACE_DATA(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("InterfaceClassGuid", GUID),
        ("Flags", wintypes.DWORD),
        ("Reserved", ULONG_PTR),
    ]


class HIDD_ATTRIBUTES(ctypes.Structure):
    _fields_ = [
        ("Size", wintypes.ULONG),
        ("VendorID", wintypes.USHORT),
        ("ProductID", wintypes.USHORT),
        ("VersionNumber", wintypes.USHORT),
    ]


class HIDP_CAPS(ctypes.Structure):
    _fields_ = [
        ("Usage", wintypes.USHORT),
        ("UsagePage", wintypes.USHORT),
        ("InputReportByteLength", wintypes.USHORT),
        ("OutputReportByteLength", wintypes.USHORT),
        ("FeatureReportByteLength", wintypes.USHORT),
        ("Reserved", wintypes.USHORT * 17),
        ("NumberLinkCollectionNodes", wintypes.USHORT),
        ("NumberInputButtonCaps", wintypes.USHORT),
        ("NumberInputValueCaps", wintypes.USHORT),
        ("NumberInputDataIndices", wintypes.USHORT),
        ("NumberOutputButtonCaps", wintypes.USHORT),
        ("NumberOutputValueCaps", wintypes.USHORT),
        ("NumberOutputDataIndices", wintypes.USHORT),
        ("NumberFeatureButtonCaps", wintypes.USHORT),
        ("NumberFeatureValueCaps", wintypes.USHORT),
        ("NumberFeatureDataIndices", wintypes.USHORT),
    ]


class DEV_BROADCAST_DEVICEINTERFACE_W(ctypes.Structure):
    _fields_ = [
        ("dbcc_size", wintypes.DWORD),
        ("dbcc_devicetype", wintypes.DWORD),
        ("dbcc_reserved", wintypes.DWORD),
        ("dbcc_classguid", GUID),
        ("dbcc_name", wintypes.WCHAR * 1),
    ]


WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
MONITORENUMPROC = ctypes.WINFUNCTYPE(
    wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.LPARAM
)


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
        ("hIconSm", wintypes.HICON),
    ]


# kernel32
kernel32.CreateFileW.argtypes = [
    wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
    wintypes.DWORD, wintypes.DWORD, HANDLE,
]
kernel32.CreateFileW.restype = HANDLE
kernel32.CloseHandle.argtypes = [HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL
kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
kernel32.GetModuleHandleW.restype = wintypes.HMODULE
kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
kernel32.CreateMutexW.restype = HANDLE
kernel32.OpenMutexW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
kernel32.OpenMutexW.restype = HANDLE
kernel32.LocalFree.argtypes = [ctypes.c_void_p]
kernel32.LocalFree.restype = wintypes.HLOCAL

# hid
hid.HidD_GetHidGuid.argtypes = [ctypes.POINTER(GUID)]
hid.HidD_GetHidGuid.restype = None
hid.HidD_GetAttributes.argtypes = [HANDLE, ctypes.POINTER(HIDD_ATTRIBUTES)]
hid.HidD_GetAttributes.restype = wintypes.BOOLEAN
hid.HidD_GetSerialNumberString.argtypes = [HANDLE, ctypes.c_void_p, wintypes.ULONG]
hid.HidD_GetSerialNumberString.restype = wintypes.BOOLEAN
hid.HidD_GetPreparsedData.argtypes = [HANDLE, ctypes.POINTER(ctypes.c_void_p)]
hid.HidD_GetPreparsedData.restype = wintypes.BOOLEAN
hid.HidD_FreePreparsedData.argtypes = [ctypes.c_void_p]
hid.HidD_FreePreparsedData.restype = wintypes.BOOLEAN
hid.HidP_GetCaps.argtypes = [ctypes.c_void_p, ctypes.POINTER(HIDP_CAPS)]
hid.HidP_GetCaps.restype = wintypes.LONG
hid.HidD_SetOutputReport.argtypes = [HANDLE, ctypes.c_void_p, wintypes.ULONG]
hid.HidD_SetOutputReport.restype = wintypes.BOOLEAN

# setupapi
setupapi.SetupDiGetClassDevsW.argtypes = [ctypes.POINTER(GUID), wintypes.LPCWSTR, wintypes.HWND, wintypes.DWORD]
setupapi.SetupDiGetClassDevsW.restype = HDEVINFO
setupapi.SetupDiEnumDeviceInterfaces.argtypes = [
    HDEVINFO, ctypes.c_void_p, ctypes.POINTER(GUID), wintypes.DWORD, ctypes.POINTER(SP_DEVICE_INTERFACE_DATA)
]
setupapi.SetupDiEnumDeviceInterfaces.restype = wintypes.BOOL
setupapi.SetupDiGetDeviceInterfaceDetailW.argtypes = [
    HDEVINFO, ctypes.POINTER(SP_DEVICE_INTERFACE_DATA), ctypes.c_void_p,
    wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p,
]
setupapi.SetupDiGetDeviceInterfaceDetailW.restype = wintypes.BOOL
setupapi.SetupDiDestroyDeviceInfoList.argtypes = [HDEVINFO]
setupapi.SetupDiDestroyDeviceInfoList.restype = wintypes.BOOL

# user32
user32.EnumDisplayMonitors.argtypes = [wintypes.HDC, ctypes.POINTER(wintypes.RECT), MONITORENUMPROC, wintypes.LPARAM]
user32.EnumDisplayMonitors.restype = wintypes.BOOL
user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
user32.RegisterClassExW.restype = wintypes.ATOM
user32.CreateWindowExW.argtypes = [
    wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, ctypes.c_void_p,
]
user32.CreateWindowExW.restype = wintypes.HWND
user32.DestroyWindow.argtypes = [wintypes.HWND]
user32.DestroyWindow.restype = wintypes.BOOL
user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.DefWindowProcW.restype = LRESULT
user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
user32.GetMessageW.restype = wintypes.BOOL
user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.TranslateMessage.restype = wintypes.BOOL
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.DispatchMessageW.restype = LRESULT
user32.PostQuitMessage.argtypes = [ctypes.c_int]
user32.PostQuitMessage.restype = None
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.PostMessageW.restype = wintypes.BOOL
user32.SetTimer.argtypes = [wintypes.HWND, ULONG_PTR, wintypes.UINT, ctypes.c_void_p]
user32.SetTimer.restype = ULONG_PTR
user32.KillTimer.argtypes = [wintypes.HWND, ULONG_PTR]
user32.KillTimer.restype = wintypes.BOOL
user32.RegisterDeviceNotificationW.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
user32.RegisterDeviceNotificationW.restype = ctypes.c_void_p
user32.UnregisterDeviceNotification.argtypes = [ctypes.c_void_p]
user32.UnregisterDeviceNotification.restype = wintypes.BOOL
user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
user32.FindWindowW.restype = wintypes.HWND


# ---------------------------------------------------------------------------
# Core logic: monitor counting + Vendor HID discovery & reporting
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class DeskHopDevice:
    path: str
    serial: str
    bcd_device: int
    out_report_len: int


def get_active_monitor_count() -> int:
    """Count active monitors currently attached to the Windows desktop."""
    monitors: List[Tuple[int, int, int, int]] = []

    @MONITORENUMPROC
    def _cb(_hmon, _hdc, rect_ptr, _lparam):
        r = rect_ptr.contents
        monitors.append((r.left, r.top, r.right, r.bottom))
        return True

    if not user32.EnumDisplayMonitors(None, None, _cb, 0):
        raise OSError(ctypes.get_last_error(), "EnumDisplayMonitors failed")

    count = len(monitors)
    return max(MIN_SCREEN_COUNT, min(MAX_SCREEN_COUNT, count))


def get_hid_guid() -> GUID:
    guid = GUID()
    hid.HidD_GetHidGuid(ctypes.byref(guid))
    return guid


def _open_hid(path: str, access: int) -> Optional[int]:
    handle = kernel32.CreateFileW(
        path,
        access,
        FILE_SHARE_READ | FILE_SHARE_WRITE,
        None,
        OPEN_EXISTING,
        0,
        None,
    )
    if handle == INVALID_HANDLE_VALUE or handle == 0:
        return None
    return handle


def discover_deskhop_vendor_devices(serial_filter: Optional[str] = None) -> List[DeskHopDevice]:
    """Find DeskHop Vendor HID interfaces (VID=1209 PID=C000 UsagePage=0xFF00 Usage=0x10)."""
    hid_guid = get_hid_guid()
    dev_info = setupapi.SetupDiGetClassDevsW(
        ctypes.byref(hid_guid), None, None, DIGCF_PRESENT | DIGCF_DEVICEINTERFACE
    )
    if dev_info == INVALID_HANDLE_VALUE or not dev_info:
        return []

    found: List[DeskHopDevice] = []
    target_serial = serial_filter.upper() if serial_filter else None

    try:
        idx = 0
        while True:
            if_data = SP_DEVICE_INTERFACE_DATA()
            if_data.cbSize = ctypes.sizeof(SP_DEVICE_INTERFACE_DATA)
            ok = setupapi.SetupDiEnumDeviceInterfaces(
                dev_info, None, ctypes.byref(hid_guid), idx, ctypes.byref(if_data)
            )
            if not ok:
                err = ctypes.get_last_error()
                if err == ERROR_NO_MORE_ITEMS:
                    break
                break
            idx += 1

            req_size = wintypes.DWORD(0)
            setupapi.SetupDiGetDeviceInterfaceDetailW(
                dev_info, ctypes.byref(if_data), None, 0, ctypes.byref(req_size), None
            )
            if req_size.value == 0:
                continue

            buf = ctypes.create_string_buffer(req_size.value)
            # cbSize for SP_DEVICE_INTERFACE_DETAIL_DATA_W is 8 on 64-bit, 6 on 32-bit
            cb_size = 8 if ctypes.sizeof(ctypes.c_void_p) == 8 else 6
            ctypes.memmove(buf, ctypes.byref(wintypes.DWORD(cb_size)), 4)

            if not setupapi.SetupDiGetDeviceInterfaceDetailW(
                dev_info, ctypes.byref(if_data), buf, req_size.value, None, None
            ):
                continue

            device_path = ctypes.wstring_at(ctypes.addressof(buf) + 4)

            # Query-only open (access=0) succeeds for every HID device without admin
            h = _open_hid(device_path, 0)
            if h is None:
                continue
            try:
                attrs = HIDD_ATTRIBUTES()
                attrs.Size = ctypes.sizeof(HIDD_ATTRIBUTES)
                if not hid.HidD_GetAttributes(h, ctypes.byref(attrs)):
                    continue
                if attrs.VendorID != DESKHOP_VID or attrs.ProductID != DESKHOP_PID:
                    continue

                preparsed = ctypes.c_void_p()
                if not hid.HidD_GetPreparsedData(h, ctypes.byref(preparsed)):
                    continue
                try:
                    caps = HIDP_CAPS()
                    if hid.HidP_GetCaps(preparsed, ctypes.byref(caps)) != HIDP_STATUS_SUCCESS:
                        continue
                finally:
                    hid.HidD_FreePreparsedData(preparsed)

                if caps.UsagePage != VENDOR_USAGE_PAGE or caps.Usage != VENDOR_USAGE:
                    continue

                serial_buf = ctypes.create_unicode_buffer(128)
                serial = ""
                if hid.HidD_GetSerialNumberString(h, serial_buf, ctypes.sizeof(serial_buf)):
                    serial = serial_buf.value.strip().upper()

                if target_serial and serial != target_serial:
                    continue

                found.append(
                    DeskHopDevice(
                        path=device_path,
                        serial=serial,
                        bcd_device=int(attrs.VersionNumber),
                        out_report_len=int(caps.OutputReportByteLength),
                    )
                )
            finally:
                kernel32.CloseHandle(h)
    finally:
        setupapi.SetupDiDestroyDeviceInfoList(dev_info)

    return found


def build_screen_count_report(count: int) -> bytes:
    if not (MIN_SCREEN_COUNT <= count <= MAX_SCREEN_COUNT):
        raise ValueError(f"screen_count must be {MIN_SCREEN_COUNT}..{MAX_SCREEN_COUNT}, got {count}")
    data = bytes([count, 0, 0, 0, 0, 0, 0, 0])
    checksum = 0
    for b in data:
        checksum ^= b
    return bytes([REPORT_ID_VENDOR, START1, START2, SET_SCREEN_COUNT_MSG]) + data + bytes([checksum])


def send_screen_count(dev: DeskHopDevice, count: int) -> Tuple[bool, str]:
    report = build_screen_count_report(count)
    if dev.out_report_len and len(report) < dev.out_report_len:
        report = report + bytes(dev.out_report_len - len(report))

    # Try standard non-admin Vendor HID open modes in order
    h = None
    for access in (GENERIC_READ | GENERIC_WRITE, GENERIC_WRITE, 0):
        h = _open_hid(dev.path, access)
        if h is not None:
            break
    if h is None:
        return False, f"CreateFileW failed (winerr={ctypes.get_last_error()})"

    try:
        buf = (ctypes.c_ubyte * len(report))(*report)
        ok = hid.HidD_SetOutputReport(h, buf, len(report))
        if not ok:
            return False, f"HidD_SetOutputReport failed (winerr={ctypes.get_last_error()})"
        return True, "ok"
    finally:
        kernel32.CloseHandle(h)


# ---------------------------------------------------------------------------
# Per-user (non-admin) Windows startup registration & runtime state paths
# ---------------------------------------------------------------------------
def _interactive_user_context() -> Tuple[int, str, Path, str]:
    """Resolve (reg_hive, subkey_prefix, local_appdata, label) for the interactive desktop user.

    Under normal non-admin execution (including IT-locked PCs), USERNAME matches the WTS
    interactive user and this uses HKEY_CURRENT_USER directly without touching HKLM/HKU.
    Under Windows 11 Administrator Protection (TypeOfAdminApprovalMode=2), elevated shells
    run under a shadow-admin account (e.g. ADMIN_<user>) whose HKCU never executes at login;
    in that case we resolve the interactive desktop user's SID in HKEY_USERS.
    """
    current_user = os.environ.get("USERNAME", "")
    fallback_local = Path(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~\\AppData\\Local"))
    try:
        wtsapi32 = ctypes.WinDLL("wtsapi32", use_last_error=True)
        wtsapi32.WTSQuerySessionInformationW.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, ctypes.c_int,
            ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.DWORD),
        ]
        wtsapi32.WTSQuerySessionInformationW.restype = wintypes.BOOL
        wtsapi32.WTSFreeMemory.argtypes = [ctypes.c_void_p]
        wtsapi32.WTSFreeMemory.restype = None

        buf = ctypes.c_void_p()
        bytes_ret = wintypes.DWORD(0)
        wts_user = ""
        # WTS_CURRENT_SESSION = 0xFFFFFFFF, WTSUserName = 5
        if wtsapi32.WTSQuerySessionInformationW(None, 0xFFFFFFFF, 5, ctypes.byref(buf), ctypes.byref(bytes_ret)) and buf.value:
            try:
                wts_user = ctypes.wstring_at(buf.value)
            finally:
                wtsapi32.WTSFreeMemory(buf)

        if not wts_user or wts_user.lower() == current_user.lower():
            return (winreg.HKEY_CURRENT_USER, "", fallback_local, f"HKCU ({current_user or 'current'})")

        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        advapi32.LookupAccountNameW.argtypes = [
            wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD),
            wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD),
        ]
        advapi32.LookupAccountNameW.restype = wintypes.BOOL
        advapi32.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
        advapi32.ConvertSidToStringSidW.restype = wintypes.BOOL

        sid_size = wintypes.DWORD(0)
        dom_size = wintypes.DWORD(0)
        sid_use = wintypes.DWORD(0)
        advapi32.LookupAccountNameW(None, wts_user, None, ctypes.byref(sid_size), None, ctypes.byref(dom_size), ctypes.byref(sid_use))
        if sid_size.value == 0:
            return (winreg.HKEY_CURRENT_USER, "", fallback_local, f"HKCU ({current_user or 'current'})")

        sid_buf = ctypes.create_string_buffer(sid_size.value)
        dom_buf = ctypes.create_unicode_buffer(max(dom_size.value, 1))
        if not advapi32.LookupAccountNameW(
            None, wts_user, sid_buf, ctypes.byref(sid_size), dom_buf, ctypes.byref(dom_size), ctypes.byref(sid_use)
        ):
            return (winreg.HKEY_CURRENT_USER, "", fallback_local, f"HKCU ({current_user or 'current'})")

        str_sid_ptr = ctypes.c_void_p()
        if not advapi32.ConvertSidToStringSidW(sid_buf, ctypes.byref(str_sid_ptr)) or not str_sid_ptr.value:
            return (winreg.HKEY_CURRENT_USER, "", fallback_local, f"HKCU ({current_user or 'current'})")
        try:
            sid_str = ctypes.wstring_at(str_sid_ptr.value)
        finally:
            kernel32.LocalFree(str_sid_ptr)

        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            rf"SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList\{sid_str}",
        ) as k:
            profile_path, _ = winreg.QueryValueEx(k, "ProfileImagePath")
        local_dir = Path(os.path.expandvars(str(profile_path))) / "AppData" / "Local"
        with winreg.OpenKey(winreg.HKEY_USERS, sid_str, 0, winreg.KEY_READ):
            pass
        return (winreg.HKEY_USERS, f"{sid_str}\\", local_dir, f"HKU\\{sid_str} ({wts_user})")
    except OSError:
        return (winreg.HKEY_CURRENT_USER, "", fallback_local, f"HKCU ({current_user or 'current'})")


def _state_dir() -> Path:
    _, _, local_appdata, _ = _interactive_user_context()
    return local_appdata / "DeskHop"


def _log_file() -> Path:
    return _state_dir() / "screen_count_sync.log"


def _pid_file() -> Path:
    return _state_dir() / "screen_count_sync.pid"


def _append_log(line: str) -> None:
    try:
        path = _log_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size > LOG_MAX_BYTES:
            tail = path.read_bytes()[-LOG_KEEP_BYTES:]
            nl = tail.find(b"\n")
            if nl != -1:
                tail = tail[nl + 1:]
            path.write_bytes(tail)
        with path.open("a", encoding="utf-8", newline="\n") as f:
            f.write(line + "\n")
    except OSError:
        pass


def _read_last_log_line() -> Optional[str]:
    try:
        path = _log_file()
        if not path.exists():
            return None
        lines = [ln.strip() for ln in path.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
        return lines[-1] if lines else None
    except OSError:
        return None


def _pythonw_executable() -> str:
    """Resolve base Python's pythonw.exe so startup never pins a disposable project .venv."""
    candidates = [
        os.path.join(sys.base_prefix, "pythonw.exe"),
        os.path.join(os.path.dirname(sys.executable), "pythonw.exe"),
        os.path.join(sys.base_prefix, "python.exe"),
    ]
    for candidate in candidates:
        if os.path.exists(candidate):
            return os.path.abspath(candidate)
    return os.path.abspath(sys.executable)


def install_startup(serial_filter: Optional[str]) -> Tuple[str, str]:
    script_path = str(Path(__file__).resolve())
    pyw = _pythonw_executable()
    cmd = f'"{pyw}" "{script_path}"'
    if serial_filter:
        cmd += f" --serial {serial_filter}"
    hive, prefix, _, label = _interactive_user_context()
    with winreg.OpenKey(hive, f"{prefix}{RUN_REG_PATH}", 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, RUN_REG_NAME, 0, winreg.REG_SZ, cmd)
    # If invoked elevated under a shadow-admin account, remove any stray shadow HKCU entry
    if hive != winreg.HKEY_CURRENT_USER:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_REG_PATH, 0, winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, RUN_REG_NAME)
        except OSError:
            pass
    return cmd, label


def uninstall_startup() -> bool:
    removed = False
    hive, prefix, _, _ = _interactive_user_context()
    targets = [(hive, f"{prefix}{RUN_REG_PATH}")]
    if hive != winreg.HKEY_CURRENT_USER:
        targets.append((winreg.HKEY_CURRENT_USER, RUN_REG_PATH))
    for h, subkey in targets:
        try:
            with winreg.OpenKey(h, subkey, 0, winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, RUN_REG_NAME)
            removed = True
        except FileNotFoundError:
            pass
    return removed


def get_startup_entry() -> Tuple[Optional[str], str]:
    hive, prefix, _, label = _interactive_user_context()
    try:
        with winreg.OpenKey(hive, f"{prefix}{RUN_REG_PATH}", 0, winreg.KEY_QUERY_VALUE) as key:
            val, _ = winreg.QueryValueEx(key, RUN_REG_NAME)
            return str(val), label
    except FileNotFoundError:
        return None, label


def is_daemon_running() -> Tuple[bool, Optional[int]]:
    h = kernel32.OpenMutexW(SYNCHRONIZE, False, MUTEX_NAME)
    if not h:
        return False, None
    kernel32.CloseHandle(h)
    pid: Optional[int] = None
    try:
        raw = _pid_file().read_text(encoding="utf-8").strip()
        if raw.isdigit():
            pid = int(raw)
    except OSError:
        pass
    return True, pid


def start_daemon(serial_filter: Optional[str]) -> Tuple[bool, str]:
    running, pid = is_daemon_running()
    if running:
        return True, f"already running (pid={pid or 'unknown'})"

    script_path = str(Path(__file__).resolve())
    pyw = _pythonw_executable()
    cmd = [pyw, script_path]
    if serial_filter:
        cmd.extend(["--serial", serial_filter])

    creationflags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        creationflags=creationflags,
    )

    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        running, pid = is_daemon_running()
        if running:
            return True, f"started (pid={pid or 'unknown'})"
        time.sleep(0.1)
    return False, f"spawned via {pyw}, but daemon mutex did not appear within 3 s (check {_log_file()})"


def stop_daemon() -> Tuple[bool, str]:
    running, pid = is_daemon_running()
    if not running:
        return True, "not running"

    hwnd = user32.FindWindowW(None, WINDOW_TITLE)
    if not hwnd:
        return False, f"daemon mutex is held (pid={pid or 'unknown'}), but hidden window was not found"

    user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        still_running, _ = is_daemon_running()
        if not still_running:
            return True, f"stopped (was pid={pid or 'unknown'})"
        time.sleep(0.1)
    return False, f"sent WM_CLOSE to pid={pid or 'unknown'}, but daemon is still running"


def _device_broadcast_name(lparam: int) -> str:
    if not lparam:
        return ""
    try:
        dev_type = ctypes.c_uint32.from_address(lparam + 4).value
        if dev_type != DBT_DEVTYP_DEVICEINTERFACE:
            return ""
        name_offset = DEV_BROADCAST_DEVICEINTERFACE_W.dbcc_name.offset
        return ctypes.wstring_at(lparam + name_offset)
    except (ValueError, OSError):
        return ""


# ---------------------------------------------------------------------------
# Event-driven background daemon (0% idle CPU, no admin required)
# ---------------------------------------------------------------------------
class DisplaySyncDaemon:
    def __init__(self, serial_filter: Optional[str], verbose: bool, dry_run: bool) -> None:
        self.serial_filter = serial_filter
        self.verbose = verbose
        self.dry_run = dry_run
        self.hwnd: Optional[int] = None
        self.dev_notify = None
        self._mutex: Optional[int] = None
        self.last_count: Optional[int] = None
        self.last_paths: Tuple[str, ...] = ()
        self._pending_reason: str = "timer"
        self._pending_force: bool = False
        self._wndproc_ref = WNDPROC(self._wndproc)

    def _log(self, msg: str) -> None:
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        line = f"[{ts}] [pid={os.getpid()}] {msg}"
        _append_log(line)
        if self.verbose and sys.stdout is not None:
            print(line, flush=True)

    def sync_now(self, reason: str, force: bool = False) -> None:
        try:
            count = get_active_monitor_count()
            devices = discover_deskhop_vendor_devices(self.serial_filter)
            paths = tuple(sorted(d.path for d in devices))

            if not devices:
                if force or self.last_paths:
                    self._log(f"{reason}: monitors={count}, no DeskHop Vendor HID (1209:C000 FF00:10) found")
                self.last_paths = ()
                if self.hwnd:
                    user32.SetTimer(self.hwnd, TIMER_RETRY_ID, RETRY_MS, None)
                return

            if self.hwnd:
                user32.KillTimer(self.hwnd, TIMER_RETRY_ID)

            if not force and count == self.last_count and paths == self.last_paths:
                return

            all_ok = True
            for dev in devices:
                if self.dry_run:
                    self._log(f"{reason}: [dry-run] would send screen_count={count} to {dev.serial or dev.path}")
                    continue
                ok, detail = send_screen_count(dev, count)
                if not ok:
                    all_ok = False
                status = "OK" if ok else f"FAIL ({detail})"
                self._log(
                    f"{reason}: screen_count={count} -> serial={dev.serial or 'unknown'} "
                    f"bcd=0x{dev.bcd_device:04x} [{status}]"
                )

            if all_ok:
                self.last_count = count
                self.last_paths = paths
            elif self.hwnd:
                user32.SetTimer(self.hwnd, TIMER_RETRY_ID, RETRY_MS, None)
        except Exception as exc:
            self._log(f"{reason}: error during sync: {type(exc).__name__}: {exc}")
            if self.hwnd:
                user32.SetTimer(self.hwnd, TIMER_RETRY_ID, RETRY_MS, None)

    def _schedule_sync(self, reason: str, force: bool = False, delay_ms: int = DEBOUNCE_MS) -> None:
        self._pending_reason = reason
        if force:
            self._pending_force = True
        if self.hwnd:
            user32.SetTimer(self.hwnd, TIMER_DEBOUNCE_ID, delay_ms, None)

    def _poll_display_change(self) -> None:
        try:
            count = get_active_monitor_count()
        except OSError:
            return
        if count != self.last_count or not self.last_paths:
            self.sync_now("poll")

    def _wndproc(self, hwnd, msg, wparam, lparam):
        try:
            if msg == WM_DISPLAYCHANGE:
                self._schedule_sync("WM_DISPLAYCHANGE")
                return 0
            if msg == WM_DEVICECHANGE:
                if wparam == DBT_DEVICEARRIVAL:
                    name = _device_broadcast_name(lparam).lower()
                    is_deskhop = (not name) or ("vid_1209&pid_c000" in name)
                    self._schedule_sync("WM_DEVICECHANGE(arrival)", force=is_deskhop)
                elif wparam == DBT_DEVICEREMOVECOMPLETE:
                    name = _device_broadcast_name(lparam).lower()
                    if (not name) or ("vid_1209&pid_c000" in name):
                        self.last_paths = ()
                    self._schedule_sync("WM_DEVICECHANGE(remove)")
                elif wparam == DBT_DEVNODES_CHANGED:
                    self._schedule_sync("WM_DEVICECHANGE(devnodes)")
                return 0
            if msg == WM_POWERBROADCAST:
                if wparam in (PBT_APMRESUMEAUTOMATIC, PBT_APMRESUMESUSPEND):
                    self._schedule_sync("WM_POWERBROADCAST", force=True, delay_ms=RESUME_DEBOUNCE_MS)
                return 0
            if msg == WM_TIMER:
                if wparam == TIMER_DEBOUNCE_ID:
                    user32.KillTimer(hwnd, TIMER_DEBOUNCE_ID)
                    reason = self._pending_reason
                    force = self._pending_force
                    self._pending_force = False
                    self.sync_now(reason, force=force)
                    return 0
                if wparam == TIMER_RETRY_ID:
                    self.sync_now("retry")
                    return 0
                if wparam == TIMER_POLL_ID:
                    self._poll_display_change()
                    return 0
            if msg == WM_CLOSE:
                user32.DestroyWindow(hwnd)
                return 0
            if msg == WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
        except Exception as exc:
            self._log(f"_wndproc error (msg=0x{msg:x}): {type(exc).__name__}: {exc}")
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def run(self) -> None:
        mutex = kernel32.CreateMutexW(None, False, MUTEX_NAME)
        if not mutex:
            raise OSError(ctypes.get_last_error(), "CreateMutexW failed")
        if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(mutex)
            self._log("Another DeskHop screen_count sync daemon is already running; exiting.")
            return
        self._mutex = mutex

        pid_path = _pid_file()
        try:
            pid_path.parent.mkdir(parents=True, exist_ok=True)
            pid_path.write_text(str(os.getpid()), encoding="utf-8")
        except OSError:
            pass

        hinst = kernel32.GetModuleHandleW(None)
        cls_name = f"DeskHopScreenCountSync_{os.getpid()}"

        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.lpfnWndProc = self._wndproc_ref
        wc.hInstance = hinst
        wc.lpszClassName = cls_name
        if not user32.RegisterClassExW(ctypes.byref(wc)):
            kernel32.CloseHandle(mutex)
            self._mutex = None
            raise OSError(ctypes.get_last_error(), "RegisterClassExW failed")

        # Must be a hidden top-level window (NOT HWND_MESSAGE) to receive WM_DISPLAYCHANGE broadcasts
        hwnd = user32.CreateWindowExW(0, cls_name, WINDOW_TITLE, 0, 0, 0, 0, 0, None, None, hinst, None)
        if not hwnd:
            kernel32.CloseHandle(mutex)
            self._mutex = None
            raise OSError(ctypes.get_last_error(), "CreateWindowExW failed")
        self.hwnd = hwnd

        # Register for HID device arrival/removal notifications
        flt = DEV_BROADCAST_DEVICEINTERFACE_W()
        flt.dbcc_size = ctypes.sizeof(DEV_BROADCAST_DEVICEINTERFACE_W)
        flt.dbcc_devicetype = DBT_DEVTYP_DEVICEINTERFACE
        flt.dbcc_classguid = get_hid_guid()
        self.dev_notify = user32.RegisterDeviceNotificationW(
            hwnd, ctypes.byref(flt), DEVICE_NOTIFY_WINDOW_HANDLE
        )
        user32.SetTimer(hwnd, TIMER_POLL_ID, POLL_MS, None)

        def _handle_sigint(_sig, _frame):
            if self.hwnd:
                user32.PostMessageW(self.hwnd, WM_CLOSE, 0, 0)

        signal.signal(signal.SIGINT, _handle_sigint)

        self._log("DeskHop screen_count sync started (event-driven + 3s display poll, non-admin)")
        self.sync_now("startup", force=True)

        msg = wintypes.MSG()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            self._log("DeskHop screen_count sync stopping")
            if self.hwnd:
                user32.KillTimer(self.hwnd, TIMER_DEBOUNCE_ID)
                user32.KillTimer(self.hwnd, TIMER_RETRY_ID)
                user32.KillTimer(self.hwnd, TIMER_POLL_ID)
            if self.dev_notify:
                user32.UnregisterDeviceNotification(self.dev_notify)
                self.dev_notify = None
            if self.hwnd:
                user32.DestroyWindow(self.hwnd)
                self.hwnd = None
            try:
                if pid_path.exists() and pid_path.read_text(encoding="utf-8").strip() == str(os.getpid()):
                    pid_path.unlink()
            except OSError:
                pass
            if self._mutex:
                kernel32.CloseHandle(self._mutex)
                self._mutex = None


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Sync live Windows monitor count to DeskHop over Vendor HID (no admin required)."
    )
    ap.add_argument("--once", action="store_true", help="Detect and push current monitor count once, then exit")
    ap.add_argument("--count", type=int, default=None, help="Override monitor count (1..16) with --once")
    ap.add_argument("--serial", type=str, default=None, help="Only target a specific DeskHop board serial (hex)")
    ap.add_argument("--dry-run", action="store_true", help="Discover monitors & DeskHop devices without sending")
    ap.add_argument("--status", action="store_true", help="Print monitor count, DeskHop devices, daemon state, and HKCU startup")
    ap.add_argument("--install-startup", action="store_true", help="Register per-user HKCU Run entry (no admin)")
    ap.add_argument("--uninstall-startup", action="store_true", help="Remove per-user HKCU Run entry")
    ap.add_argument("--start", action="store_true", help="Start background daemon via pythonw.exe and verify it is alive")
    ap.add_argument("--stop", action="store_true", help="Stop running background daemon cleanly")
    ap.add_argument("-v", "--verbose", action="store_true", help="Log sync events to stdout (in addition to log file)")
    args = ap.parse_args()

    if args.stop:
        ok, detail = stop_daemon()
        print(f"Daemon stop: {detail}")
        if not ok:
            return 1
        if not (args.start or args.install_startup or args.uninstall_startup or args.status):
            return 0

    if args.uninstall_startup:
        removed = uninstall_startup()
        print("Removed per-user startup entry." if removed else "No startup entry was installed.")
        if not (args.start or args.status):
            return 0

    if args.install_startup:
        cmd, label = install_startup(args.serial)
        print(f"Installed per-user startup entry ({label}\\{RUN_REG_PATH}\\{RUN_REG_NAME}):\n  {cmd}")
        if not (args.start or args.status):
            return 0

    if args.start:
        ok, detail = start_daemon(args.serial)
        print(f"Daemon start: {detail}")
        if not ok:
            return 1
        if not args.status:
            return 0

    if args.status:
        count = get_active_monitor_count()
        devs = discover_deskhop_vendor_devices(args.serial)
        entry, label = get_startup_entry()
        running, pid = is_daemon_running()
        last_log = _read_last_log_line()
        print(f"Active Windows monitors: {count}")
        print(f"DeskHop Vendor HID devices (1209:C000 FF00:10): {len(devs)}")
        for d in devs:
            print(f"  - serial={d.serial or 'unknown'} bcdDevice=0x{d.bcd_device:04x} outLen={d.out_report_len}")
        print(f"Daemon running: {'yes (pid=' + str(pid or 'unknown') + ')' if running else 'NO'}")
        print(f"Per-user startup ({label}): {entry or 'not installed'}")
        print(f"Log file: {_log_file()}")
        if last_log:
            print(f"Last log: {last_log}")
        return 0

    if args.once or args.count is not None:
        count = args.count if args.count is not None else get_active_monitor_count()
        devs = discover_deskhop_vendor_devices(args.serial)
        if not devs:
            print(f"Monitors={count}, but no DeskHop Vendor HID (1209:C000 FF00:10) found.")
            print("Note: Flash updated firmware (bcdDevice >= 0x0102) so normal mode exposes Vendor HID.")
            return 1
        rc = 0
        for d in devs:
            if args.dry_run:
                print(f"[dry-run] Would send screen_count={count} -> serial={d.serial or 'unknown'}")
                continue
            ok, detail = send_screen_count(d, count)
            print(f"screen_count={count} -> serial={d.serial or 'unknown'} (bcd=0x{d.bcd_device:04x}): {detail}")
            if not ok:
                rc = 1
        return rc

    daemon = DisplaySyncDaemon(serial_filter=args.serial, verbose=args.verbose, dry_run=args.dry_run)
    daemon.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
