"""Zero-dependency Windows serial diagnostic monitor for DeskHop DH_DEBUG boards.

Auto-discovers DeskHop USB CDC COM ports (VID 1209:C000 / 2E8A:107C), streams
live role (A/B), PIO-USB mount, keyboard, mouse, and UART events, and accepts
interactive commands (s=status, h=hwinfo, b=blink+uart, t=toggle A/B, l=loopback,
w=wireprobe, p=rxsample, k=txbreak, x=pinscan, flash=bootsel).
"""
from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes as wt
import json
import msvcrt
import subprocess
import sys
import threading
import time

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
OPEN_EXISTING = 3
SETDTR = 5
SETRTS = 3


class DCB(ctypes.Structure):
    _fields_ = [
        ("DCBlength", wt.DWORD),
        ("BaudRate", wt.DWORD),
        ("fBinary", wt.DWORD, 1),
        ("fParity", wt.DWORD, 1),
        ("fOutxCtsFlow", wt.DWORD, 1),
        ("fOutxDsrFlow", wt.DWORD, 1),
        ("fDtrControl", wt.DWORD, 2),
        ("fDsrSensitivity", wt.DWORD, 1),
        ("fTXContinueOnXoff", wt.DWORD, 1),
        ("fOutX", wt.DWORD, 1),
        ("fInX", wt.DWORD, 1),
        ("fErrorChar", wt.DWORD, 1),
        ("fNull", wt.DWORD, 1),
        ("fRtsControl", wt.DWORD, 2),
        ("fAbortOnError", wt.DWORD, 1),
        ("fDummy2", wt.DWORD, 17),
        ("wReserved", wt.WORD),
        ("XonLim", wt.WORD),
        ("XoffLim", wt.WORD),
        ("ByteSize", wt.BYTE),
        ("Parity", wt.BYTE),
        ("StopBits", wt.BYTE),
        ("XonChar", ctypes.c_char),
        ("XoffChar", ctypes.c_char),
        ("ErrorChar", ctypes.c_char),
        ("EofChar", ctypes.c_char),
        ("EvtChar", ctypes.c_char),
        ("wReserved1", wt.WORD),
    ]


class COMMTIMEOUTS(ctypes.Structure):
    _fields_ = [
        ("ReadIntervalTimeout", wt.DWORD),
        ("ReadTotalTimeoutMultiplier", wt.DWORD),
        ("ReadTotalTimeoutConstant", wt.DWORD),
        ("WriteTotalTimeoutMultiplier", wt.DWORD),
        ("WriteTotalTimeoutConstant", wt.DWORD),
    ]


kernel32.CreateFileW.restype = ctypes.c_void_p
kernel32.ReadFile.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD), ctypes.c_void_p]
kernel32.ReadFile.restype = wt.BOOL
kernel32.WriteFile.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD), ctypes.c_void_p]
kernel32.WriteFile.restype = wt.BOOL
kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
kernel32.CloseHandle.restype = wt.BOOL
kernel32.GetCommState.argtypes = [ctypes.c_void_p, ctypes.POINTER(DCB)]
kernel32.GetCommState.restype = wt.BOOL
kernel32.SetCommState.argtypes = [ctypes.c_void_p, ctypes.POINTER(DCB)]
kernel32.SetCommState.restype = wt.BOOL
kernel32.SetCommTimeouts.argtypes = [ctypes.c_void_p, ctypes.POINTER(COMMTIMEOUTS)]
kernel32.SetCommTimeouts.restype = wt.BOOL
kernel32.EscapeCommFunction.argtypes = [ctypes.c_void_p, wt.DWORD]
kernel32.EscapeCommFunction.restype = wt.BOOL


def _check_win32(ok: int, what: str, port: str) -> None:
    if not ok:
        err = ctypes.get_last_error()
        raise OSError(err, f"{what} failed on {port} (WinError {err})")


def find_deskhop_ports() -> list[tuple[str, str]]:
    """Return [(COMx, instance_id)] for present DeskHop CDC serial ports."""
    ps = (
        "Get-PnpDevice -PresentOnly -Class Ports -ErrorAction SilentlyContinue | "
        "Where-Object { $_.InstanceId -match 'VID_1209&PID_C000|VID_2E8A&PID_107C' } | "
        "ForEach-Object { [PSCustomObject]@{ Name=$_.FriendlyName; Id=$_.InstanceId } } | "
        "ConvertTo-Json -Compress"
    )
    out = subprocess.check_output(["pwsh", "-NoProfile", "-Command", ps], text=True).strip()
    if not out:
        return []
    rows = json.loads(out)
    if isinstance(rows, dict):
        rows = [rows]
    found: list[tuple[str, str]] = []
    for row in rows:
        name = row.get("Name", "")
        if "(COM" in name:
            com = name.split("(")[-1].rstrip(")")
            found.append((com, row.get("Id", "")))
    return sorted(found)


def open_serial(port: str, baud: int = 115200) -> int:
    h = kernel32.CreateFileW(f"\\\\.\\{port}", GENERIC_READ | GENERIC_WRITE, 0, None, OPEN_EXISTING, 0, None)
    if h == INVALID_HANDLE_VALUE or not h:
        err = ctypes.get_last_error()
        raise OSError(err, f"Failed to open {port} (WinError {err})")
    try:
        dcb = DCB(DCBlength=ctypes.sizeof(DCB))
        _check_win32(kernel32.GetCommState(h, ctypes.byref(dcb)), "GetCommState", port)
        dcb.BaudRate = baud
        dcb.ByteSize = 8
        dcb.Parity = 0
        dcb.StopBits = 0
        dcb.fBinary = 1
        dcb.fDtrControl = 1  # DTR_CONTROL_ENABLE
        dcb.fRtsControl = 1  # RTS_CONTROL_ENABLE
        _check_win32(kernel32.SetCommState(h, ctypes.byref(dcb)), "SetCommState", port)
        timeouts = COMMTIMEOUTS(
            ReadIntervalTimeout=20,
            ReadTotalTimeoutMultiplier=0,
            ReadTotalTimeoutConstant=100,
            WriteTotalTimeoutMultiplier=0,
            WriteTotalTimeoutConstant=500,
        )
        _check_win32(kernel32.SetCommTimeouts(h, ctypes.byref(timeouts)), "SetCommTimeouts", port)
        _check_win32(kernel32.EscapeCommFunction(h, SETDTR), "EscapeCommFunction(SETDTR)", port)
        _check_win32(kernel32.EscapeCommFunction(h, SETRTS), "EscapeCommFunction(SETRTS)", port)
    except Exception:
        kernel32.CloseHandle(h)
        raise
    return h


def write_serial(port: str, handle: int, data: bytes) -> None:
    view = memoryview(data)
    offset = 0
    while offset < len(view):
        chunk = bytes(view[offset:])
        written = wt.DWORD(0)
        _check_win32(kernel32.WriteFile(handle, chunk, len(chunk), ctypes.byref(written), None), "WriteFile", port)
        if written.value == 0:
            raise OSError(f"Short write (0 bytes) on {port}")
        offset += written.value


def reader_loop(port: str, handle: int, stop: threading.Event, lost: threading.Event) -> None:
    buf = ctypes.create_string_buffer(512)
    nread = wt.DWORD(0)
    partial = ""
    while not stop.is_set():
        ok = kernel32.ReadFile(handle, buf, 512, ctypes.byref(nread), None)
        if not ok:
            if not stop.is_set():
                err = ctypes.get_last_error()
                print(f"[{port}] disconnected (WinError {err})", flush=True)
                lost.set()
            break
        if nread.value:
            text = partial + buf.raw[: nread.value].decode("utf-8", errors="replace")
            lines = text.splitlines(keepends=True)
            partial = ""
            for ln in lines:
                if ln.endswith(("\n", "\r")):
                    clean = ln.rstrip("\r\n")
                    if clean:
                        print(f"[{port}] {clean}", flush=True)
                else:
                    partial = ln


def main() -> int:
    ap = argparse.ArgumentParser(description="DeskHop DH_DEBUG USB CDC serial monitor")
    ap.add_argument("--port", action="append", help="Explicit COM port(s), e.g. --port COM7")
    ap.add_argument("--cmd", help="Send a command on connect (e.g. s, b, t, flash)")
    ap.add_argument("--duration", type=float, default=0.0, help="Seconds to capture before exiting (0 = interactive)")
    args = ap.parse_args()

    ports = [(p, "manual") for p in args.port] if args.port else find_deskhop_ports()
    if not ports:
        print("No DeskHop debug COM ports found (VID 1209:C000 / 2E8A:107C).", file=sys.stderr)
        print("Flash build-debug/deskhop.uf2 onto the board(s) first.", file=sys.stderr)
        return 1

    handles: list[tuple[str, int]] = []
    stop = threading.Event()
    lost_ports: dict[str, threading.Event] = {}
    threads: list[threading.Thread] = []

    try:
        for com, inst in ports:
            print(f"Opening {com} ({inst}) ...", flush=True)
            h = open_serial(com)
            handles.append((com, h))
            ev = threading.Event()
            lost_ports[com] = ev
            t = threading.Thread(target=reader_loop, args=(com, h, stop, ev))
            t.start()
            threads.append(t)

        cmd_clean = args.cmd.strip().lower() if args.cmd else ""
        flash_target: str | None = None
        if args.cmd:
            time.sleep(0.25)
            # Send toggle/blink/flash only to first port to avoid double-toggling or multi-BOOTSEL collisions.
            single_target = cmd_clean in ("t", "b", "flash")
            targets = handles[:1] if single_target else handles
            payload = cmd_clean.encode("ascii") if single_target else args.cmd.encode("ascii")
            if cmd_clean == "flash":
                flash_target = targets[0][0]
            for com, h in targets:
                print(f"[{com}] >> {payload.decode('ascii', errors='replace')}", flush=True)
                write_serial(com, h, payload)

        if args.duration > 0:
            deadline = time.monotonic() + args.duration
            while time.monotonic() < deadline and not any(ev.is_set() for ev in lost_ports.values()):
                time.sleep(0.05)
            if flash_target is not None:
                target_lost = lost_ports[flash_target].is_set()
                other_lost = any(ev.is_set() for com, ev in lost_ports.items() if com != flash_target)
                return 0 if (target_lost and not other_lost) else 2
            return 2 if any(ev.is_set() for ev in lost_ports.values()) else 0

        print("Interactive keys (single-char): s=status  h=hwinfo  b=blink->peer (first port)  t=toggle A/B (first port)  l=loopback  w=wireprobe  p=rxsample  k=txbreak  x=pinscan  q=quit", flush=True)
        print("Note: to reboot one board into BOOTSEL, run: python diag_monitor.py --port COMx --cmd flash --duration 2", flush=True)
        while not any(ev.is_set() for ev in lost_ports.values()):
            if msvcrt.kbhit():
                ch = msvcrt.getwch()
                if ch in ("q", "Q", "\x03"):
                    break
                if ch in ("s", "S", "?", "h", "H", "l", "L", "w", "W", "p", "P", "k", "K", "x", "X"):
                    for com, h in handles:
                        write_serial(com, h, ch.encode("ascii"))
                elif ch in ("t", "T", "b", "B"):
                    com, h = handles[0]
                    write_serial(com, h, ch.lower().encode("ascii"))
            time.sleep(0.05)
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        for t in threads:
            t.join(timeout=1.0)
        for _, h in handles:
            kernel32.CloseHandle(h)
    return 2 if any(ev.is_set() for ev in lost_ports.values()) else 0


if __name__ == "__main__":
    raise SystemExit(main())
