"""NIST WWVB AM (SP 432) and Enhanced PM (Rev 1.13 BPSK + Hamming(31,26)) stream decoder."""

from __future__ import annotations

import calendar
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from wwvb_simulator.receiver.dsp import DemodMode, DemodulatedSecond
from wwvb_simulator.wwvb.encoder import (
    AMSymbol,
    DSTStatus,
    DST_LS_TABLE,
    LeapSecondWarning,
    PARITY_TAPS,
    SYNC_T_BITS,
    WWVB_PM_EPOCH,
    compute_hamming_parity,
)


def _build_hamming_syndrome_map() -> dict[int, tuple[str, int]]:
    """Precompute 5-bit Hamming(31,26) syndrome -> ('data', bit_idx) or ('parity', par_idx)."""
    table: dict[int, tuple[str, int]] = {}
    for p_idx in range(5):
        table[1 << p_idx] = ("parity", p_idx)
    for d_idx in range(26):
        syn = 0
        for p_idx, taps in enumerate(PARITY_TAPS):
            if d_idx in taps:
                syn |= 1 << p_idx
        table[syn] = ("data", d_idx)
    return table


_HAMMING_SYNDROME_MAP = _build_hamming_syndrome_map()
_REVERSE_DST_LS: dict[tuple[int, int, int, int, int], tuple[DSTStatus, LeapSecondWarning]] = {
    code: key for key, code in DST_LS_TABLE.items()
}


@dataclass(frozen=True)
class DecodedFrameResult:
    """Result of decoding a single 60-second AM or PM frame."""

    source: str  # "AM" or "PM"
    minute_utc: datetime  # The minute represented by this 60-second frame
    dut1_tenths: int | None
    dst_status: DSTStatus | None
    leap_year: bool | None
    leap_second: LeapSecondWarning
    quality: float  # 0.0..1.0
    ecc_corrected: int = 0  # 0 or 1 (PM Hamming correction)
    pm_inverted: bool = False  # True if Costas locked at 180 deg inverted polarity


@dataclass(frozen=True)
class DecodedWWVBTime:
    """Live receiver synchronization & decoded time state."""

    locked: bool = False
    am_locked: bool = False
    pm_locked: bool = False
    sources_agree: bool = False
    frame_aligned: bool = False
    current_second: int | None = None  # 0..59 if aligned
    last_decoded_minute_utc: datetime | None = None
    # Reference instant: at `anchor_mono`, exact true UTC timestamp was `anchor_true_unix`
    anchor_true_unix: float = 0.0
    anchor_mono: float = 0.0
    pc_offset_s: float = 0.0  # true_utc - local_pc_utc
    dut1_tenths: int = 0
    dst_status: DSTStatus = DSTStatus.NOT_IN_EFFECT
    leap_year: bool = False
    leap_second: LeapSecondWarning = LeapSecondWarning.NONE
    pm_ecc_corrected: int = 0
    pm_polarity_inverted: bool = False
    decoded_frames_count: int = 0
    am_bits_current: tuple[str, ...] = ()  # Up to 60 chars ('0','1','M','.')
    pm_bits_current: tuple[str, ...] = ()  # Up to 60 chars ('0','1','.')
    status_text: str = "WAITING FOR CARRIER"

    def current_utc_timestamp(self, now_mono: float | None = None) -> float | None:
        if not self.locked or self.anchor_mono <= 0.0:
            return None
        mono = time.monotonic() if now_mono is None else now_mono
        return self.anchor_true_unix + (mono - self.anchor_mono)

    def current_utc_datetime(self, now_mono: float | None = None) -> datetime | None:
        ts = self.current_utc_timestamp(now_mono)
        if ts is None:
            return None
        return datetime.fromtimestamp(ts, tz=timezone.utc)


def _decode_bcd_value(bits: list[int], weights: tuple[int, ...]) -> int | None:
    """Decode weighted BCD bits and verify each decimal digit is 0..9."""
    hundreds = 0
    tens = 0
    ones = 0
    for b, w in zip(bits, weights):
        if b not in (0, 1):
            return None
        if w >= 100:
            hundreds += b * (w // 100)
        elif w >= 10:
            tens += b * (w // 10)
        else:
            ones += b * w
    if hundreds > 9 or tens > 9 or ones > 9:
        return None
    return hundreds * 100 + tens * 10 + ones


def decode_am_frame(symbols: list[AMSymbol]) -> DecodedFrameResult | None:
    """Decode a 60-second NIST SP 432 AM/PWM frame. Returns None if invalid."""
    if len(symbols) != 60:
        return None

    marker_positions = (0, 9, 19, 29, 39, 49, 59)
    marker_hits = sum(1 for i in marker_positions if symbols[i] == AMSymbol.MARK)
    if marker_hits < 6:
        return None

    unused_positions = (4, 10, 11, 14, 20, 21, 24, 34, 35, 44, 54)
    unused_hits = sum(1 for i in unused_positions if symbols[i] == AMSymbol.ZERO)
    if unused_hits < 9:
        return None

    def bit_at(pos: int) -> int | None:
        if symbols[pos] == AMSymbol.ZERO:
            return 0
        if symbols[pos] == AMSymbol.ONE:
            return 1
        return None

    def read_field(positions: tuple[int, ...], weights: tuple[int, ...]) -> int | None:
        raw = [bit_at(p) for p in positions]
        if any(v is None for v in raw):
            return None
        return _decode_bcd_value([int(v) for v in raw if v is not None], weights)

    minute = read_field((1, 2, 3, 5, 6, 7, 8), (40, 20, 10, 8, 4, 2, 1))
    hour = read_field((12, 13, 15, 16, 17, 18), (20, 10, 8, 4, 2, 1))
    doy = read_field((22, 23, 25, 26, 27, 28, 30, 31, 32, 33), (200, 100, 80, 40, 20, 10, 8, 4, 2, 1))
    dut1_mag = read_field((40, 41, 42, 43), (8, 4, 2, 1))
    year2 = read_field((45, 46, 47, 48, 50, 51, 52, 53), (80, 40, 20, 10, 8, 4, 2, 1))

    if minute is None or hour is None or doy is None or dut1_mag is None or year2 is None:
        return None
    if not (0 <= minute <= 59 and 0 <= hour <= 23 and 1 <= doy <= 366 and 0 <= dut1_mag <= 9):
        return None

    year = 2000 + year2
    is_leap = calendar.isleap(year)
    if doy == 366 and not is_leap:
        return None

    ly_bit = bit_at(55)
    lsw_bit = bit_at(56)
    dst1 = bit_at(57)
    dst0 = bit_at(58)
    s36, s37, s38 = bit_at(36), bit_at(37), bit_at(38)

    if None in (ly_bit, lsw_bit, dst1, dst0, s36, s37, s38):
        return None
    if bool(ly_bit) != is_leap:
        return None
    # Verify valid DUT1 sign pattern (+: 1,0,1; -: 0,1,0)
    if (s36, s37, s38) == (1, 0, 1):
        dut1_tenths = dut1_mag
    elif (s36, s37, s38) == (0, 1, 0):
        dut1_tenths = -dut1_mag
    else:
        return None

    dst_map = {
        (0, 0): DSTStatus.NOT_IN_EFFECT,
        (1, 0): DSTStatus.BEGINS_TODAY,
        (1, 1): DSTStatus.IN_EFFECT,
        (0, 1): DSTStatus.ENDS_TODAY,
    }
    dst_status = dst_map[(int(dst1), int(dst0))]
    leap_sec = LeapSecondWarning.POSITIVE if lsw_bit else LeapSecondWarning.NONE

    try:
        dt = datetime(year, 1, 1, hour, minute, tzinfo=timezone.utc) + timedelta(days=doy - 1)
    except ValueError:
        return None

    quality = (marker_hits / 7.0) * 0.6 + (unused_hits / 11.0) * 0.4
    return DecodedFrameResult(
        source="AM",
        minute_utc=dt,
        dut1_tenths=dut1_tenths,
        dst_status=dst_status,
        leap_year=is_leap,
        leap_second=leap_sec,
        quality=quality,
    )


def _decode_pm_with_polarity(bits: list[int], inverted: bool) -> DecodedFrameResult | None:
    """Attempt Enhanced PM (BPSK) decode with Hamming(31,26) single-bit ECC."""
    b = [1 - x if inverted else x for x in bits]

    # Check 13-bit sync_T (0..12) + bit 59 == 0 (14 bits total)
    sync_matches = sum(1 for i in range(13) if b[i] == SYNC_T_BITS[i]) + (1 if b[59] == 0 else 0)
    if sync_matches < 13:
        return None

    # Extract 5 parity bits time_par[4..0] from seconds 13..17
    rx_par = [b[17], b[16], b[15], b[14], b[13]]  # indexed [0..4]

    # Extract 26-bit time_min_26 from seconds 18, 20..28, 30..38, 40..46
    time_positions = (
        (18, 25),
        (20, 24), (21, 23), (22, 22), (23, 21), (24, 20), (25, 19), (26, 18), (27, 17), (28, 16),
        (30, 15), (31, 14), (32, 13), (33, 12), (34, 11), (35, 10), (36, 9), (37, 8), (38, 7),
        (40, 6), (41, 5), (42, 4), (43, 3), (44, 2), (45, 1), (46, 0),
    )
    time_min = 0
    for sec, bit_idx in time_positions:
        if b[sec]:
            time_min |= 1 << bit_idx

    calc_par = compute_hamming_parity(time_min)
    syndrome = 0
    for p_idx in range(5):
        if rx_par[p_idx] != calc_par[p_idx]:
            syndrome |= 1 << p_idx

    ecc_corrected = 0
    if syndrome != 0:
        fix = _HAMMING_SYNDROME_MAP.get(syndrome)
        if fix is None:
            return None
        kind, idx = fix
        if kind == "data":
            time_min ^= 1 << idx
        ecc_corrected = 1
        # Re-verify parity after correction (only for data-bit flip)
        if kind == "data" and compute_hamming_parity(time_min) != tuple(rx_par):
            return None

    # Sanity check: reasonable century range (2000..2099 => ~52.6M minutes)
    if time_min > 53_000_000:
        return None

    # Bonus structural checks: bit 19 == time[0], bit 29 == 0, bit 39 == 1
    struct_hits = (
        int(b[19] == (time_min & 1))
        + int(b[29] == 0)
        + int(b[39] == 1)
    )
    if struct_hits < 2:
        return None

    # Decode dst_ls[4..0] from seconds 47, 48, 50, 51, 52 (nearest Hamming match)
    dst_ls_tuple = (b[47], b[48], b[50], b[51], b[52])
    if dst_ls_tuple in _REVERSE_DST_LS:
        dst_status, leap_sec = _REVERSE_DST_LS[dst_ls_tuple]
        dst_exact = True
    else:
        # Allow 1-bit error tolerance on dst_ls
        best_dist = 99
        best_val = (DSTStatus.NOT_IN_EFFECT, LeapSecondWarning.NONE)
        for code, val in _REVERSE_DST_LS.items():
            d = sum(1 for x, y in zip(code, dst_ls_tuple) if x != y)
            if d < best_dist:
                best_dist = d
                best_val = val
        if best_dist > 1:
            return None
        dst_status, leap_sec = best_val
        dst_exact = False

    dt = WWVB_PM_EPOCH + timedelta(minutes=time_min)
    quality = (sync_matches / 14.0) * 0.5 + (struct_hits / 3.0) * 0.25 + (0.25 if (ecc_corrected == 0 and dst_exact) else 0.15)
    return DecodedFrameResult(
        source="PM",
        minute_utc=dt,
        dut1_tenths=None,
        dst_status=dst_status,
        leap_year=calendar.isleap(dt.year),
        leap_second=leap_sec,
        quality=quality,
        ecc_corrected=ecc_corrected,
        pm_inverted=inverted,
    )


def decode_pm_frame(bits: list[int]) -> DecodedFrameResult | None:
    """Decode a 60-second Enhanced WWVB PM (BPSK) frame, automatically resolving 180° polarity."""
    if len(bits) != 60:
        return None
    normal = _decode_pm_with_polarity(bits, inverted=False)
    inverted = _decode_pm_with_polarity(bits, inverted=True)
    if normal and inverted:
        return normal if normal.quality >= inverted.quality else inverted
    return normal or inverted


class WWVBStreamDecoder:
    """Rolling real-time WWVB AM + PM frame synchronizer and time tracker."""

    def __init__(self, mode: DemodMode = DemodMode.AM_AND_PM) -> None:
        self._lock = threading.Lock()
        self._mode = mode
        self._history: deque[DemodulatedSecond] = deque(maxlen=130)
        self._state = DecodedWWVBTime()
        self._minute_start_idx: int | None = None  # index into _history_seq_num where sec 0 began
        self._total_secs: int = 0
        self._pm_polarity_inv: bool = False

    def set_mode(self, mode: DemodMode) -> None:
        with self._lock:
            self._mode = mode

    def reset(self) -> None:
        with self._lock:
            self._history.clear()
            self._state = DecodedWWVBTime()
            self._minute_start_idx = None
            self._total_secs = 0
            self._pm_polarity_inv = False

    @property
    def state(self) -> DecodedWWVBTime:
        with self._lock:
            return self._state

    def push_second(self, sec: DemodulatedSecond) -> DecodedWWVBTime:
        """Ingest one demodulated 1.000 s interval and update frame alignment / time lock."""
        with self._lock:
            self._history.append(sec)
            cur_seq = self._total_secs
            self._total_secs += 1

            hist = list(self._history)
            n = len(hist)
            mode = self._mode

            # --- 1. Early minute-start alignment detection (gives live progress during first minute!) ---
            if mode in (DemodMode.AM_AND_PM, DemodMode.AM_ONLY) and n >= 2:
                # Double-marker (:59 = M followed by :00 = M) marks second 0!
                if hist[-2].am_symbol == AMSymbol.MARK and hist[-1].am_symbol == AMSymbol.MARK:
                    # Only snap if not already locked at a different offset, or if this is our first alignment
                    self._minute_start_idx = cur_seq

            if mode in (DemodMode.AM_AND_PM, DemodMode.PM_ONLY) and n >= 14:
                # 14-bit PM sync word (bit 59 = 0 + sync_T[0..12]) ending at second 12!
                tail14 = [h.pm_bit for h in hist[-14:]]
                target14 = [0] + list(SYNC_T_BITS)
                m_norm = sum(1 for a, b in zip(tail14, target14) if a == b)
                m_inv = sum(1 for a, b in zip(tail14, target14) if (1 - a) == b)
                if m_norm >= 13:
                    self._pm_polarity_inv = False
                    self._minute_start_idx = cur_seq - 12
                elif m_inv >= 13:
                    self._pm_polarity_inv = True
                    self._minute_start_idx = cur_seq - 12

            # --- 2. Full 60-second frame decode check ---
            am_res: DecodedFrameResult | None = None
            pm_res: DecodedFrameResult | None = None
            if n >= 60:
                window60 = hist[-60:]
                if mode in (DemodMode.AM_AND_PM, DemodMode.AM_ONLY):
                    am_res = decode_am_frame([h.am_symbol for h in window60])
                if mode in (DemodMode.AM_AND_PM, DemodMode.PM_ONLY):
                    pm_res = decode_pm_frame([h.pm_bit for h in window60])
                    if pm_res is not None:
                        self._pm_polarity_inv = pm_res.pm_inverted

            prev = self._state
            if am_res is not None or pm_res is not None:
                # We just completed second :59 of `decoded_minute`, so exact UTC RIGHT NOW is decoded_minute + 1 min!
                primary = pm_res if (pm_res is not None and am_res is None) else (am_res or pm_res)
                assert primary is not None

                agree = (
                    am_res is not None
                    and pm_res is not None
                    and am_res.minute_utc == pm_res.minute_utc
                )
                # Prefer PM if AM+PM disagree and PM had 0 ECC errors, else AM
                chosen = pm_res if (pm_res is not None and pm_res.ecc_corrected == 0) else primary
                true_utc_now = chosen.minute_utc + timedelta(minutes=1)
                true_unix_now = true_utc_now.timestamp()
                pc_offset_s = true_unix_now - sec.end_unix_ts

                # Next second will be :00 of the new minute
                self._minute_start_idx = cur_seq + 1

                dut1 = am_res.dut1_tenths if (am_res and am_res.dut1_tenths is not None) else prev.dut1_tenths
                dst = chosen.dst_status if chosen.dst_status is not None else prev.dst_status
                ly = chosen.leap_year if chosen.leap_year is not None else calendar.isleap(true_utc_now.year)
                ls = chosen.leap_second

                tag_parts = []
                if am_res is not None:
                    tag_parts.append("AM")
                if pm_res is not None:
                    ecc_s = " (1b ECC)" if pm_res.ecc_corrected else ""
                    tag_parts.append(f"PM{ecc_s}")
                status_msg = f"LOCKED ({'+'.join(tag_parts)})" + (" — VERIFIED" if agree else "")

                am_ribbon = tuple(h.am_symbol.code for h in hist[-60:])
                pm_ribbon = tuple(str(1 - h.pm_bit if self._pm_polarity_inv else h.pm_bit) for h in hist[-60:])

                self._state = DecodedWWVBTime(
                    locked=True,
                    am_locked=am_res is not None or prev.am_locked,
                    pm_locked=pm_res is not None or prev.pm_locked,
                    sources_agree=agree,
                    frame_aligned=True,
                    current_second=59,
                    last_decoded_minute_utc=chosen.minute_utc,
                    anchor_true_unix=true_unix_now,
                    anchor_mono=sec.end_mono_ts,
                    pc_offset_s=pc_offset_s,
                    dut1_tenths=dut1,
                    dst_status=dst,
                    leap_year=ly,
                    leap_second=ls,
                    pm_ecc_corrected=pm_res.ecc_corrected if pm_res else 0,
                    pm_polarity_inverted=self._pm_polarity_inv,
                    decoded_frames_count=prev.decoded_frames_count + 1,
                    am_bits_current=am_ribbon,
                    pm_bits_current=pm_ribbon,
                    status_text=status_msg,
                )
                return self._state

            # --- 3. Intermediate second update (while acquiring or tracking between minute edges) ---
            aligned_sec: int | None = None
            am_ribbon_list: list[str] = ["."] * 60
            pm_ribbon_list: list[str] = ["."] * 60

            if self._minute_start_idx is not None:
                offset = cur_seq - self._minute_start_idx
                if offset >= 60:
                    self._minute_start_idx += 60 * (offset // 60)
                    offset = cur_seq - self._minute_start_idx
                aligned_sec = offset % 60
                # Populate bits received in the current minute so far
                start_in_hist = n - 1 - aligned_sec
                for s_idx in range(aligned_sec + 1):
                    h_idx = start_in_hist + s_idx
                    if 0 <= h_idx < n:
                        am_ribbon_list[s_idx] = hist[h_idx].am_symbol.code
                        pbit = 1 - hist[h_idx].pm_bit if self._pm_polarity_inv else hist[h_idx].pm_bit
                        pm_ribbon_list[s_idx] = str(pbit)

                # If already time-locked, discipline our anchor to each incoming 1 Hz tick edge!
                if prev.locked:
                    est_true = prev.anchor_true_unix + (sec.end_mono_ts - prev.anchor_mono)
                    snapped_true = round(est_true)
                    new_offset = snapped_true - sec.end_unix_ts
                    base_status = prev.status_text.split("  [SEC :")[0]
                    self._state = DecodedWWVBTime(
                        locked=True,
                        am_locked=prev.am_locked,
                        pm_locked=prev.pm_locked,
                        sources_agree=prev.sources_agree,
                        frame_aligned=True,
                        current_second=aligned_sec,
                        last_decoded_minute_utc=prev.last_decoded_minute_utc,
                        anchor_true_unix=float(snapped_true),
                        anchor_mono=sec.end_mono_ts,
                        pc_offset_s=new_offset,
                        dut1_tenths=prev.dut1_tenths,
                        dst_status=prev.dst_status,
                        leap_year=prev.leap_year,
                        leap_second=prev.leap_second,
                        pm_ecc_corrected=prev.pm_ecc_corrected,
                        pm_polarity_inverted=self._pm_polarity_inv,
                        decoded_frames_count=prev.decoded_frames_count,
                        am_bits_current=tuple(am_ribbon_list),
                        pm_bits_current=tuple(pm_ribbon_list),
                        status_text=f"{base_status}  [SEC :{aligned_sec:02d}]",
                    )
                else:
                    self._state = DecodedWWVBTime(
                        locked=False,
                        frame_aligned=True,
                        current_second=aligned_sec,
                        pm_polarity_inverted=self._pm_polarity_inv,
                        am_bits_current=tuple(am_ribbon_list),
                        pm_bits_current=tuple(pm_ribbon_list),
                        status_text=f"MINUTE ALIGNED — RECEIVING SEC :{aligned_sec:02d}/59",
                    )
            else:
                # Not yet minute-aligned; show rolling tail of received symbols
                tail = hist[-60:]
                am_tail = tuple(h.am_symbol.code for h in tail) + (".",) * max(0, 60 - len(tail))
                pm_tail = tuple(str(h.pm_bit) for h in tail) + (".",) * max(0, 60 - len(tail))
                self._state = DecodedWWVBTime(
                    locked=prev.locked,
                    am_locked=prev.am_locked,
                    pm_locked=prev.pm_locked,
                    sources_agree=prev.sources_agree,
                    frame_aligned=False,
                    current_second=None,
                    last_decoded_minute_utc=prev.last_decoded_minute_utc,
                    anchor_true_unix=prev.anchor_true_unix,
                    anchor_mono=prev.anchor_mono,
                    pc_offset_s=prev.pc_offset_s,
                    dut1_tenths=prev.dut1_tenths,
                    dst_status=prev.dst_status,
                    leap_year=prev.leap_year,
                    leap_second=prev.leap_second,
                    decoded_frames_count=prev.decoded_frames_count,
                    am_bits_current=am_tail,
                    pm_bits_current=pm_tail,
                    status_text=f"1 Hz TICK LOCKED — HUNTING :00 SYNC ({n}s rx)",
                )

            return self._state
