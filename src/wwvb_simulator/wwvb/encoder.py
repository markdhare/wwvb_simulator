"""NIST WWVB Amplitude Modulation (SP 432) and Enhanced Phase Modulation (BPSK) encoder.

References:
- NIST Special Publication 432 (WWVB Legacy AM/PWM 60 kHz Time Code)
- NIST "Enhanced WWVB Broadcast Format" (Rev 1.13, Nov 2013, John Lowe)

Timing convention within each 1.000 s interval:
- t = 0.000 s: Carrier drops by 17 dB (legacy: 10 dB).
- t = 0.100 s: BPSK carrier phase transitions to current second's PM bit (0 -> 0 deg, 1 -> 180 deg).
               During [0.000, 0.100), carrier retains the previous second's phase.
- t = 0.200 s (ZERO), 0.500 s (ONE), or 0.800 s (MARK): Carrier returns to full power (0 dB).
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from enum import Enum

# Epoch for the 26-bit enhanced BPSK minute counter: 2000-01-01 00:00:00 UTC
WWVB_PM_EPOCH = datetime(2000, 1, 1, 0, 0, tzinfo=timezone.utc)

# 13-bit synchronization word for standard 1-minute PM Time Frames (seconds 0..12)
SYNC_T_BITS: tuple[int, ...] = (0, 0, 1, 1, 1, 0, 1, 1, 0, 1, 0, 0, 0)

# Hamming(31, 26) parity check tap indices over time[25:0] (bit 0 = LSB, bit 25 = MSB)
# NIST Enhanced WWVB Spec Table 3: time_par[0..4]
PARITY_TAPS: tuple[tuple[int, ...], ...] = (
    (23, 21, 20, 17, 16, 15, 14, 13, 9, 8, 6, 5, 4, 2, 0),  # time_par[0]
    (24, 22, 21, 18, 17, 16, 15, 14, 10, 9, 7, 6, 5, 3, 1),  # time_par[1]
    (25, 23, 22, 19, 18, 17, 16, 15, 11, 10, 8, 7, 6, 4, 2),  # time_par[2]
    (24, 21, 19, 18, 15, 14, 13, 12, 11, 7, 6, 4, 3, 2, 0),  # time_par[3]
    (25, 22, 20, 19, 16, 15, 14, 13, 12, 8, 7, 5, 4, 3, 1),  # time_par[4]
)

# Position marker seconds in a standard 60-second frame
MARKER_SECONDS = frozenset({0, 9, 19, 29, 39, 49, 59})

# Phase transition offset after the top of the second (100 ms per NIST BPSK spec)
PM_TRANSITION_OFFSET_S = 0.100

# Standard modern WWVB AM carrier attenuation (-17 dB voltage ratio = 10^(-17/20))
DEFAULT_AM_DEPTH_DB = 17.0


class AMSymbol(Enum):
    """Legacy AM/PWM pulse-width symbol for a single second."""

    ZERO = ("0", 0.2)
    ONE = ("1", 0.5)
    MARK = ("M", 0.8)

    def __init__(self, code: str, drop_s: float) -> None:
        self.code = code
        self.drop_s = drop_s


class DSTStatus(Enum):
    """NIST WWVB Daylight Saving Time 2-bit status (AM bits 57, 58)."""

    # Tuple is (bit57 = dst_on[1] end-of-UTC-day, bit58 = dst_on[0] start-of-UTC-day)
    NOT_IN_EFFECT = (0, 0, "Standard Time (DST Off)")
    BEGINS_TODAY = (1, 0, "DST Begins Today (Spring Forward)")
    IN_EFFECT = (1, 1, "Daylight Saving Time (DST On)")
    ENDS_TODAY = (0, 1, "DST Ends Today (Fall Back)")

    def __init__(self, bit57: int, bit58: int, label: str) -> None:
        self.bit57 = bit57
        self.bit58 = bit58
        self.label = label


class LeapSecondWarning(Enum):
    """Leap second warning at the end of the current UTC month."""

    NONE = (0, "None")
    POSITIVE = (1, "+1s (Insert)")
    NEGATIVE = (-1, "-1s (Delete)")

    def __init__(self, delta: int, label: str) -> None:
        self.delta = delta
        self.label = label


# NIST Enhanced WWVB Table 4: 5-bit dst_ls[4:0] lookup table (MSB dst_ls[4] .. LSB dst_ls[0])
# Indexed by (DSTStatus, LeapSecondWarning)
DST_LS_TABLE: dict[tuple[DSTStatus, LeapSecondWarning], tuple[int, int, int, int, int]] = {
    (DSTStatus.NOT_IN_EFFECT, LeapSecondWarning.NONE): (0, 1, 0, 0, 0),
    (DSTStatus.NOT_IN_EFFECT, LeapSecondWarning.POSITIVE): (1, 1, 0, 0, 1),
    (DSTStatus.NOT_IN_EFFECT, LeapSecondWarning.NEGATIVE): (0, 0, 1, 0, 0),
    (DSTStatus.BEGINS_TODAY, LeapSecondWarning.NONE): (1, 0, 1, 1, 0),
    (DSTStatus.BEGINS_TODAY, LeapSecondWarning.POSITIVE): (1, 1, 0, 1, 0),
    (DSTStatus.BEGINS_TODAY, LeapSecondWarning.NEGATIVE): (1, 0, 0, 0, 0),
    (DSTStatus.IN_EFFECT, LeapSecondWarning.NONE): (0, 0, 0, 1, 1),
    (DSTStatus.IN_EFFECT, LeapSecondWarning.POSITIVE): (1, 1, 1, 1, 1),
    (DSTStatus.IN_EFFECT, LeapSecondWarning.NEGATIVE): (0, 1, 1, 0, 1),
    (DSTStatus.ENDS_TODAY, LeapSecondWarning.NONE): (1, 0, 1, 0, 1),
    (DSTStatus.ENDS_TODAY, LeapSecondWarning.POSITIVE): (1, 1, 1, 0, 0),
    (DSTStatus.ENDS_TODAY, LeapSecondWarning.NEGATIVE): (0, 1, 1, 1, 0),
}

# Standard US DST schedule codeword (2nd Sun Mar / 1st Sun Nov at 02:00 local)
# NIST Table 8: dst_next[5:0] = 011011 (even parity, Hamming distance 3)
DST_NEXT_US_STANDARD: tuple[int, int, int, int, int, int] = (0, 1, 1, 0, 1, 1)

# NIST Enhanced WWVB 6-Minute Extended Mode (minutes :10..:15 and :40..:45)
# 106-bit Fixed Timing Word (FTW)
EXTENDED_FTW: tuple[int, ...] = tuple(
    int(c)
    for c in "1101000111010110010110011011100011000010110100111010010101000010111000101101011011011111111000000100100100"
)
# 127-bit maximal-length 7-bit LFSR sequence (Table 11), doubled for circular slicing
_EXTENDED_LFSR_127: tuple[int, ...] = tuple(
    int(c)
    for c in "1111111001101101010100010010011001111000111011101011110100101100101001110010001100010111000010000110100000111110110000001010110"
)
EXTENDED_LFSR_254: tuple[int, ...] = _EXTENDED_LFSR_127 + _EXTENDED_LFSR_127


@dataclass(frozen=True)
class BitExplanation:
    """Self-documenting metadata for one second of a 60-second WWVB frame."""

    second: int
    am_symbol: AMSymbol
    am_field: str
    am_label: str
    am_description: str
    pm_bit: int
    pm_field: str
    pm_label: str
    pm_description: str

    @property
    def am_drop_s(self) -> float:
        return self.am_symbol.drop_s

    @property
    def pm_phase_deg(self) -> float:
        return 180.0 if self.pm_bit else 0.0


@dataclass(frozen=True)
class WWVBFrame:
    """Complete 60-second WWVB frame containing both AM and Enhanced PM streams."""

    utc_minute: datetime
    bits: tuple[BitExplanation, ...]
    dut1_tenths: int
    dst_status: DSTStatus
    leap_year: bool
    leap_second: LeapSecondWarning
    notice_flag: bool
    time_min_26: int
    time_par_5: tuple[int, int, int, int, int]
    dst_ls_5: tuple[int, int, int, int, int]
    dst_next_6: tuple[int, int, int, int, int, int]
    pm_extended_mode: bool = False
    pm_extended_minute_index: int | None = None  # 0..5 within 6-min block

    @property
    def am_string(self) -> str:
        """60-character AM symbol string ('0', '1', 'M')."""
        return "".join(b.am_symbol.code for b in self.bits)

    @property
    def pm_string(self) -> str:
        """60-character PM bit string ('0', '1')."""
        return "".join(str(b.pm_bit) for b in self.bits)

    @property
    def day_of_year(self) -> int:
        return self.utc_minute.timetuple().tm_yday

    def bit_at(self, second: int) -> BitExplanation:
        idx = max(0, min(len(self.bits) - 1, second))
        return self.bits[idx]

    def signal_state(
        self,
        second: int,
        subsecond_s: float,
        am_depth_db: float = DEFAULT_AM_DEPTH_DB,
        prev_pm_bit: int | None = None,
    ) -> tuple[float, bool, float, int]:
        """Return instantaneous (am_amplitude_linear, am_is_low, pm_phase_deg, active_pm_bit).

        Applies exact NIST timing:
        - AM drops at t = 0.000 s and recovers at t = am_drop_s (0.2 / 0.5 / 0.8 s).
        - PM transitions at t = 0.100 s; before 0.100 s the previous second's phase holds.
        """
        sec = max(0, min(len(self.bits) - 1, second))
        sub = max(0.0, min(0.999999, subsecond_s))
        bit = self.bits[sec]

        am_is_low = sub < bit.am_drop_s
        am_low_linear = 10.0 ** (-abs(am_depth_db) / 20.0)
        am_linear = am_low_linear if am_is_low else 1.0

        if sub < PM_TRANSITION_OFFSET_S:
            if prev_pm_bit is not None:
                active_pm = prev_pm_bit
            elif sec > 0:
                active_pm = self.bits[sec - 1].pm_bit
            else:
                # Second 59 of the preceding minute is always PM bit 0 (14th sync bit)
                active_pm = 0
        else:
            active_pm = bit.pm_bit

        pm_phase_deg = 180.0 if active_pm else 0.0
        return am_linear, am_is_low, pm_phase_deg, active_pm


def _nth_sunday(year: int, month: int, n: int) -> date:
    """Return the n-th Sunday (1-indexed) of the given year and month."""
    first = date(year, month, 1)
    # weekday(): Monday=0 .. Sunday=6
    days_until_sunday = (6 - first.weekday()) % 7
    return first + timedelta(days=days_until_sunday + 7 * (n - 1))


def us_dst_status_for_utc(dt_utc: datetime) -> DSTStatus:
    """Compute US WWVB DST status for a UTC datetime (post-2007 US Energy Policy Act rules).

    WWVB sets DST bits according to whether DST is in effect at 00:00 UTC (bit 58)
    and 24:00 UTC (bit 57) of the current UTC calendar day.
    For US rules (2nd Sunday in March, 1st Sunday in November):
    - On the 2nd Sunday of March (UTC date): BEGINS_TODAY (10)
    - Strictly between spring & fall Sundays: IN_EFFECT (11)
    - On the 1st Sunday of November (UTC date): ENDS_TODAY (01)
    - Otherwise: NOT_IN_EFFECT (00)
    """
    d = dt_utc.date()
    spring = _nth_sunday(d.year, 3, 2)
    fall = _nth_sunday(d.year, 11, 1)
    if d == spring:
        return DSTStatus.BEGINS_TODAY
    if d == fall:
        return DSTStatus.ENDS_TODAY
    if spring < d < fall:
        return DSTStatus.IN_EFFECT
    return DSTStatus.NOT_IN_EFFECT


def compute_hamming_parity(time_min_26: int) -> tuple[int, int, int, int, int]:
    """Compute NIST Hamming(31, 26) parity bits (time_par[0] .. time_par[4])."""
    par: list[int] = []
    for taps in PARITY_TAPS:
        acc = 0
        for idx in taps:
            acc ^= (time_min_26 >> idx) & 1
        par.append(acc)
    return (par[0], par[1], par[2], par[3], par[4])


def _bcd_bit(value: int, weight: int) -> int:
    """Extract a BCD weighted bit (e.g., weight 40 -> tens digit bit 2)."""
    if weight >= 100:
        digit = (value // 100) % 10
        bit_weight = weight // 100
    elif weight >= 10:
        digit = (value // 10) % 10
        bit_weight = weight // 10
    else:
        digit = value % 10
        bit_weight = weight
    return 1 if (digit & bit_weight) else 0


def encode_wwvb_frame(
    dt_utc: datetime,
    dut1_tenths: int = 0,
    dst_status: DSTStatus | None = None,
    leap_second: LeapSecondWarning = LeapSecondWarning.NONE,
    notice_flag: bool = False,
    dst_next_6: tuple[int, int, int, int, int, int] = DST_NEXT_US_STANDARD,
    allow_extended_pm: bool = True,
) -> WWVBFrame:
    """Encode a UTC minute into a complete 60-second WWVB AM + Enhanced PM frame.

    Args:
        dt_utc: Target datetime (timezone-aware UTC preferred; naive treated as UTC).
                Seconds and microseconds are normalized to 0 for the minute frame.
        dut1_tenths: UT1 - UTC in tenths of a second, clamped to [-9, +9].
        dst_status: Optional explicit DSTStatus; if None, computed using US rules.
        leap_second: Leap second warning for the current UTC month.
        notice_flag: Enhanced PM bit 49 notice indicator (normally False).
        dst_next_6: 6-bit enhanced PM next DST transition schedule (default US standard 011011).
    """
    if dt_utc.tzinfo is None:
        utc_min = dt_utc.replace(second=0, microsecond=0, tzinfo=timezone.utc)
    else:
        utc_min = dt_utc.astimezone(timezone.utc).replace(second=0, microsecond=0)

    dut1_clamped = max(-9, min(9, int(dut1_tenths)))
    dst = dst_status if dst_status is not None else us_dst_status_for_utc(utc_min)
    leap_year = calendar.isleap(utc_min.year)

    minute = utc_min.minute
    hour = utc_min.hour
    doy = utc_min.timetuple().tm_yday
    year2 = utc_min.year % 100
    dut1_mag = abs(dut1_clamped)
    dut1_pos = 1 if dut1_clamped >= 0 else 0
    dut1_neg = 1 if dut1_clamped < 0 else 0
    lsw_am = 1 if leap_second != LeapSecondWarning.NONE else 0

    # --- Build Legacy AM / PWM stream (60 seconds) ---
    # Each entry: (AMSymbol, field_group, short_label, detailed_description)
    am_entries: list[tuple[AMSymbol, str, str, str]] = []

    def sym(val: int) -> AMSymbol:
        return AMSymbol.ONE if val else AMSymbol.ZERO

    am_spec: dict[int, tuple[AMSymbol, str, str, str]] = {
        0: (AMSymbol.MARK, "MARKER", "FRM", "Frame Reference Marker (0.8s drop; follows :59 P0)"),
        1: (sym(_bcd_bit(minute, 40)), "MINUTE", "M40", f"Minute tens weight 40 (min={minute:02d})"),
        2: (sym(_bcd_bit(minute, 20)), "MINUTE", "M20", f"Minute tens weight 20 (min={minute:02d})"),
        3: (sym(_bcd_bit(minute, 10)), "MINUTE", "M10", f"Minute tens weight 10 (min={minute:02d})"),
        4: (AMSymbol.ZERO, "UNUSED", "0", "Unweighted / always 0"),
        5: (sym(_bcd_bit(minute, 8)), "MINUTE", "M8", f"Minute ones weight 8 (min={minute:02d})"),
        6: (sym(_bcd_bit(minute, 4)), "MINUTE", "M4", f"Minute ones weight 4 (min={minute:02d})"),
        7: (sym(_bcd_bit(minute, 2)), "MINUTE", "M2", f"Minute ones weight 2 (min={minute:02d})"),
        8: (sym(_bcd_bit(minute, 1)), "MINUTE", "M1", f"Minute ones weight 1 (min={minute:02d})"),
        9: (AMSymbol.MARK, "MARKER", "P1", "Position Marker P1 (0.8s drop)"),
        10: (AMSymbol.ZERO, "UNUSED", "0", "Unweighted / always 0"),
        11: (AMSymbol.ZERO, "UNUSED", "0", "Unweighted / always 0"),
        12: (sym(_bcd_bit(hour, 20)), "HOUR", "H20", f"Hour tens weight 20 (UTC {hour:02d}h)"),
        13: (sym(_bcd_bit(hour, 10)), "HOUR", "H10", f"Hour tens weight 10 (UTC {hour:02d}h)"),
        14: (AMSymbol.ZERO, "UNUSED", "0", "Unweighted / always 0"),
        15: (sym(_bcd_bit(hour, 8)), "HOUR", "H8", f"Hour ones weight 8 (UTC {hour:02d}h)"),
        16: (sym(_bcd_bit(hour, 4)), "HOUR", "H4", f"Hour ones weight 4 (UTC {hour:02d}h)"),
        17: (sym(_bcd_bit(hour, 2)), "HOUR", "H2", f"Hour ones weight 2 (UTC {hour:02d}h)"),
        18: (sym(_bcd_bit(hour, 1)), "HOUR", "H1", f"Hour ones weight 1 (UTC {hour:02d}h)"),
        19: (AMSymbol.MARK, "MARKER", "P2", "Position Marker P2 (0.8s drop)"),
        20: (AMSymbol.ZERO, "UNUSED", "0", "Unweighted / always 0"),
        21: (AMSymbol.ZERO, "UNUSED", "0", "Unweighted / always 0"),
        22: (sym(_bcd_bit(doy, 200)), "DOY", "D200", f"Day-of-year weight 200 (DOY {doy:03d})"),
        23: (sym(_bcd_bit(doy, 100)), "DOY", "D100", f"Day-of-year weight 100 (DOY {doy:03d})"),
        24: (AMSymbol.ZERO, "UNUSED", "0", "Unweighted / always 0"),
        25: (sym(_bcd_bit(doy, 80)), "DOY", "D80", f"Day-of-year weight 80 (DOY {doy:03d})"),
        26: (sym(_bcd_bit(doy, 40)), "DOY", "D40", f"Day-of-year weight 40 (DOY {doy:03d})"),
        27: (sym(_bcd_bit(doy, 20)), "DOY", "D20", f"Day-of-year weight 20 (DOY {doy:03d})"),
        28: (sym(_bcd_bit(doy, 10)), "DOY", "D10", f"Day-of-year weight 10 (DOY {doy:03d})"),
        29: (AMSymbol.MARK, "MARKER", "P3", "Position Marker P3 (0.8s drop)"),
        30: (sym(_bcd_bit(doy, 8)), "DOY", "D8", f"Day-of-year weight 8 (DOY {doy:03d})"),
        31: (sym(_bcd_bit(doy, 4)), "DOY", "D4", f"Day-of-year weight 4 (DOY {doy:03d})"),
        32: (sym(_bcd_bit(doy, 2)), "DOY", "D2", f"Day-of-year weight 2 (DOY {doy:03d})"),
        33: (sym(_bcd_bit(doy, 1)), "DOY", "D1", f"Day-of-year weight 1 (DOY {doy:03d})"),
        34: (AMSymbol.ZERO, "UNUSED", "0", "Unweighted / always 0"),
        35: (AMSymbol.ZERO, "UNUSED", "0", "Unweighted / always 0"),
        36: (sym(dut1_pos), "DUT1", "UT+", f"DUT1 sign '+' (DUT1={dut1_clamped / 10.0:+.1f}s)"),
        37: (sym(dut1_neg), "DUT1", "UT-", f"DUT1 sign '-' (DUT1={dut1_clamped / 10.0:+.1f}s)"),
        38: (sym(dut1_pos), "DUT1", "UT+", f"DUT1 sign '+' redundant (DUT1={dut1_clamped / 10.0:+.1f}s)"),
        39: (AMSymbol.MARK, "MARKER", "P4", "Position Marker P4 (0.8s drop)"),
        40: (sym(_bcd_bit(dut1_mag, 8)), "DUT1", "U.8", f"DUT1 magnitude 0.8s (|{dut1_mag / 10.0:.1f}s|)"),
        41: (sym(_bcd_bit(dut1_mag, 4)), "DUT1", "U.4", f"DUT1 magnitude 0.4s (|{dut1_mag / 10.0:.1f}s|)"),
        42: (sym(_bcd_bit(dut1_mag, 2)), "DUT1", "U.2", f"DUT1 magnitude 0.2s (|{dut1_mag / 10.0:.1f}s|)"),
        43: (sym(_bcd_bit(dut1_mag, 1)), "DUT1", "U.1", f"DUT1 magnitude 0.1s (|{dut1_mag / 10.0:.1f}s|)"),
        44: (AMSymbol.ZERO, "UNUSED", "0", "Unweighted / always 0"),
        45: (sym(_bcd_bit(year2, 80)), "YEAR", "Y80", f"Year tens weight 80 ({utc_min.year})"),
        46: (sym(_bcd_bit(year2, 40)), "YEAR", "Y40", f"Year tens weight 40 ({utc_min.year})"),
        47: (sym(_bcd_bit(year2, 20)), "YEAR", "Y20", f"Year tens weight 20 ({utc_min.year})"),
        48: (sym(_bcd_bit(year2, 10)), "YEAR", "Y10", f"Year tens weight 10 ({utc_min.year})"),
        49: (AMSymbol.MARK, "MARKER", "P5", "Position Marker P5 (0.8s drop)"),
        50: (sym(_bcd_bit(year2, 8)), "YEAR", "Y8", f"Year ones weight 8 ({utc_min.year})"),
        51: (sym(_bcd_bit(year2, 4)), "YEAR", "Y4", f"Year ones weight 4 ({utc_min.year})"),
        52: (sym(_bcd_bit(year2, 2)), "YEAR", "Y2", f"Year ones weight 2 ({utc_min.year})"),
        53: (sym(_bcd_bit(year2, 1)), "YEAR", "Y1", f"Year ones weight 1 ({utc_min.year})"),
        54: (AMSymbol.ZERO, "UNUSED", "0", "Unweighted / always 0"),
        55: (sym(1 if leap_year else 0), "FLAGS", "LYI", f"Leap Year Indicator ({'Leap' if leap_year else 'Normal'})"),
        56: (sym(lsw_am), "FLAGS", "LSW", f"Leap Second Warning ({leap_second.label})"),
        57: (sym(dst.bit57), "DST", "DST1", f"DST bit 1 / end of UTC day ({dst.label})"),
        58: (sym(dst.bit58), "DST", "DST0", f"DST bit 0 / start of UTC day ({dst.label})"),
        59: (AMSymbol.MARK, "MARKER", "P0", "Position Marker P0 (0.8s drop; precedes :00 FRM)"),
    }
    for s in range(60):
        am_entries.append(am_spec[s])

    # --- Build Enhanced PM / BPSK stream (60 seconds) ---
    # 26-bit minute count since 2000-01-01 00:00 UTC (mod 2^26)
    elapsed_minutes = int((utc_min - WWVB_PM_EPOCH).total_seconds() // 60)
    time_min_26 = elapsed_minutes & ((1 << 26) - 1)
    time_par_5 = compute_hamming_parity(time_min_26)
    dst_ls_5 = DST_LS_TABLE[(dst, leap_second)]

    def tbit(idx: int) -> int:
        return (time_min_26 >> idx) & 1

    in_extended_window = (10 <= minute < 16) or (40 <= minute < 46)
    use_extended_pm = allow_extended_pm and in_extended_window
    ext_min_idx: int | None = (minute % 10) if use_extended_pm else None

    pm_spec: dict[int, tuple[int, str, str, str]] = {}

    if use_extended_pm and ext_min_idx is not None:
        # NIST 6-minute Extended Tracking Mode (360-bit sequence: 127 LFSR + 106 FTW + 127 rev LFSR)
        dst_code = (dst.bit57 << 1) | dst.bit58
        seqno = (minute // 30) * 2
        if dst_code == 0:
            pass
        elif dst_code == 3:
            seqno += 1
        elif dst_code == 2:
            if hour < 4:
                pass
            elif hour < 11:
                seqno += 90
            else:
                seqno += 1
        elif hour < 4:
            seqno += 1
        elif hour < 11:
            seqno += 91

        info_seq = EXTENDED_LFSR_254[seqno : seqno + 127]
        full_seq = info_seq + EXTENDED_FTW + info_seq[::-1]
        base = ext_min_idx * 60
        for s in range(60):
            gidx = base + s
            bval = full_seq[gidx]
            if gidx < 127:
                fld, lbl = "EXT_LFSR", f"L{gidx}"
                desc = f"6-Min Extended Mode ({ext_min_idx + 1}/6): Forward LFSR[{gidx}] (seq={seqno})"
            elif gidx < 233:
                fidx = gidx - 127
                fld, lbl = "EXT_FTW", f"F{fidx}"
                desc = f"6-Min Extended Mode ({ext_min_idx + 1}/6): Fixed Timing Word FTW[{fidx}]"
            else:
                ridx = gidx - 233
                fld, lbl = "EXT_LFSR", f"R{ridx}"
                desc = f"6-Min Extended Mode ({ext_min_idx + 1}/6): Reversed LFSR[{ridx}] (seq={seqno})"
            pm_spec[s] = (bval, fld, lbl, desc)
    else:
        # Standard 1-minute Enhanced PM Time Frame
        # Seconds 0..12: 13-bit Sync Word sync_T[0..12]
        for s in range(13):
            pm_spec[s] = (
                SYNC_T_BITS[s],
                "SYNC",
                f"S{s}",
                f"Sync word sync_T[{s}] = {SYNC_T_BITS[s]} (0011101101000)",
            )

        # Seconds 13..17: 5-bit Hamming(31,26) parity time_par[4..0]
        for offset, pidx in enumerate((4, 3, 2, 1, 0)):
            sec = 13 + offset
            pm_spec[sec] = (
                time_par_5[pidx],
                "PARITY",
                f"P{pidx}",
                f"Hamming(31,26) parity bit time_par[{pidx}] = {time_par_5[pidx]}",
            )

        # Second 18: time[25] (MSB of 26-bit minute-of-century counter)
        pm_spec[18] = (tbit(25), "TIME", "T25", f"time[25] MSB (minute_of_century={time_min_26})")
        # Second 19: duplicate of time[0] (coincides with AM Marker P2)
        pm_spec[19] = (tbit(0), "TIME", "T0*", f"time[0] LSB copy on P2 marker (minute_of_century={time_min_26})")

        # Seconds 20..28: time[24..16]
        for offset, tidx in enumerate(range(24, 15, -1)):
            sec = 20 + offset
            pm_spec[sec] = (tbit(tidx), "TIME", f"T{tidx}", f"time[{tidx}] (minute_of_century={time_min_26})")

        # Second 29: Reserved = 0 (coincides with AM Marker P3)
        pm_spec[29] = (0, "RESERVED", "R0", "Reserved bit (fixed 0 per NIST Rev 1.13) on P3 marker")

        # Seconds 30..38: time[15..7]
        for offset, tidx in enumerate(range(15, 6, -1)):
            sec = 30 + offset
            pm_spec[sec] = (tbit(tidx), "TIME", f"T{tidx}", f"time[{tidx}] (minute_of_century={time_min_26})")

        # Second 39: Reserved = 1 (coincides with AM Marker P4)
        pm_spec[39] = (1, "RESERVED", "R1", "Reserved bit (fixed 1 per NIST Rev 1.13) on P4 marker")

        # Seconds 40..46: time[6..0]
        for offset, tidx in enumerate(range(6, -1, -1)):
            sec = 40 + offset
            pm_spec[sec] = (tbit(tidx), "TIME", f"T{tidx}", f"time[{tidx}] (minute_of_century={time_min_26})")

        # Seconds 47, 48, 50, 51, 52: dst_ls[4..0]
        dst_ls_positions = ((47, 4), (48, 3), (50, 2), (51, 1), (52, 0))
        dst_ls_str = "".join(str(b) for b in dst_ls_5)
        for sec, didx in dst_ls_positions:
            bit_val = dst_ls_5[4 - didx]
            pm_spec[sec] = (
                bit_val,
                "DST_LS",
                f"DL{didx}",
                f"dst_ls[{didx}] (code={dst_ls_str}: {dst.label}, LS={leap_second.label})",
            )

        # Second 49: Notice indicator (active-low: 1 = normal/no notice, 0 = notice pending)
        nbit = 0 if notice_flag else 1
        pm_spec[49] = (
            nbit,
            "NOTICE",
            "N",
            f"NIST Notice Indicator ({'Notice Pending (0)' if notice_flag else 'Normal / No Notice (1)'})",
        )

        # Seconds 53..58: dst_next[5..0]
        dst_next_str = "".join(str(b) for b in dst_next_6)
        for offset, nidx in enumerate((5, 4, 3, 2, 1, 0)):
            sec = 53 + offset
            bit_val = dst_next_6[offset]
            pm_spec[sec] = (
                bit_val,
                "DST_NEXT",
                f"DN{nidx}",
                f"dst_next[{nidx}] (schedule={dst_next_str})",
            )

        # Second 59: Fixed 0 (acts as 14th sync bit ahead of next minute's sync_T[0..12])
        pm_spec[59] = (0, "SYNC", "S-1", "Fixed 0 (extends next minute's 13-bit sync_T to 14 bits)")

    bits: list[BitExplanation] = []
    for s in range(60):
        am_sym, am_fld, am_lbl, am_desc = am_entries[s]
        pm_bit, pm_fld, pm_lbl, pm_desc = pm_spec[s]
        bits.append(
            BitExplanation(
                second=s,
                am_symbol=am_sym,
                am_field=am_fld,
                am_label=am_lbl,
                am_description=am_desc,
                pm_bit=pm_bit,
                pm_field=pm_fld,
                pm_label=pm_lbl,
                pm_description=pm_desc,
            )
        )

    return WWVBFrame(
        utc_minute=utc_min,
        bits=tuple(bits),
        dut1_tenths=dut1_clamped,
        dst_status=dst,
        leap_year=leap_year,
        leap_second=leap_second,
        notice_flag=notice_flag,
        time_min_26=time_min_26,
        time_par_5=time_par_5,
        dst_ls_5=dst_ls_5,
        dst_next_6=dst_next_6,
        pm_extended_mode=use_extended_pm,
        pm_extended_minute_index=ext_min_idx,
    )
