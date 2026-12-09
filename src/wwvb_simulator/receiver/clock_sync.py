"""Windows system clock synchronization helper (via kernel32.SetSystemTime).

Works directly when running with SeSystemtimePrivilege / Administrator privileges,
and can optionally invoke an elevated UAC helper or report exact privilege status
without crashing when running as a standard user under EPM.
"""

from __future__ import annotations

import ctypes
import sys
from dataclasses import dataclass
from datetime import datetime, timezone


@dataclass(frozen=True)
class ClockSyncResult:
    success: bool
    message: str
    requires_elevation: bool = False


class _SYSTEMTIME(ctypes.Structure):
    _fields_ = [
        ("wYear", ctypes.c_uint16),
        ("wMonth", ctypes.c_uint16),
        ("wDayOfWeek", ctypes.c_uint16),
        ("wDay", ctypes.c_uint16),
        ("wHour", ctypes.c_uint16),
        ("wMinute", ctypes.c_uint16),
        ("wSecond", ctypes.c_uint16),
        ("wMilliseconds", ctypes.c_uint16),
    ]


def can_set_system_time() -> bool:
    """Return True if the current process appears elevated (Windows admin check)."""
    if not sys.platform.startswith("win"):
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:  # noqa: BLE001
        return False


def set_system_utc_time(dt_utc: datetime) -> ClockSyncResult:
    """Set the Windows system UTC clock using kernel32.SetSystemTime."""
    if not sys.platform.startswith("win"):
        return ClockSyncResult(
            success=False,
            message="Direct system clock sync is currently implemented for Windows only.",
        )

    utc = dt_utc.astimezone(timezone.utc) if dt_utc.tzinfo else dt_utc.replace(tzinfo=timezone.utc)
    st = _SYSTEMTIME(
        wYear=utc.year,
        wMonth=utc.month,
        wDayOfWeek=(utc.weekday() + 1) % 7,  # Windows: Sunday=0 .. Saturday=6
        wDay=utc.day,
        wHour=utc.hour,
        wMinute=utc.minute,
        wSecond=utc.second,
        wMilliseconds=utc.microsecond // 1000,
    )

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    ok = kernel32.SetSystemTime(ctypes.byref(st))
    if ok:
        return ClockSyncResult(
            success=True,
            message=f"Windows system clock set to {utc.strftime('%Y-%m-%d %H:%M:%S.%f')[:-3]} UTC",
        )

    err = ctypes.get_last_error()
    if err == 1314:  # ERROR_PRIVILEGE_NOT_HELD
        return ClockSyncResult(
            success=False,
            requires_elevation=True,
            message="Privilege required (WinError 1314: SeSystemtimePrivilege not held). Run as Administrator or use UAC elevation.",
        )
    return ClockSyncResult(
        success=False,
        message=f"SetSystemTime failed (WinError {err}).",
    )


def set_system_utc_time_elevated(dt_utc: datetime) -> ClockSyncResult:
    """Attempt direct SetSystemTime; if privilege is missing, request UAC elevation via PowerShell."""
    res = set_system_utc_time(dt_utc)
    if res.success or not res.requires_elevation:
        return res

    if not sys.platform.startswith("win"):
        return res

    utc = dt_utc.astimezone(timezone.utc) if dt_utc.tzinfo else dt_utc.replace(tzinfo=timezone.utc)
    # Use PowerShell Set-Date with ISO UTC string via UAC ShellExecuteW "runas"
    ps_cmd = (
        f"-NoProfile -WindowStyle Hidden -Command "
        f"\"Set-Date -Date ([DateTimeOffset]::Parse('{utc.strftime('%Y-%m-%dT%H:%M:%S.%fZ')}').LocalDateTime)\""
    )
    try:
        rc = ctypes.windll.shell32.ShellExecuteW(
            None,
            "runas",
            "powershell.exe",
            ps_cmd,
            None,
            0,  # SW_HIDE
        )
        if rc > 32:
            return ClockSyncResult(
                success=True,
                message=f"Requested elevated clock sync to {utc.strftime('%Y-%m-%d %H:%M:%S')} UTC",
            )
        return ClockSyncResult(
            success=False,
            requires_elevation=True,
            message=f"UAC elevation cancelled or blocked by policy (ShellExecute code {rc}).",
        )
    except Exception as exc:  # noqa: BLE001
        return ClockSyncResult(
            success=False,
            requires_elevation=True,
            message=f"Elevated sync failed: {exc}",
        )
