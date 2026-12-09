"""Comprehensive tests for NIST WWVB AM + Enhanced PM (BPSK) encoder."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
import wwvb

from wwvb_simulator.wwvb.encoder import (
    AMSymbol,
    DSTStatus,
    LeapSecondWarning,
    SYNC_T_BITS,
    encode_wwvb_frame,
    us_dst_status_for_utc,
)


@pytest.mark.parametrize(
    ("dt", "dut1_tenths", "dst", "ls"),
    [
        (datetime(2024, 1, 15, 12, 34, tzinfo=timezone.utc), 0, DSTStatus.NOT_IN_EFFECT, LeapSecondWarning.NONE),
        (datetime(2024, 3, 10, 5, 0, tzinfo=timezone.utc), -3, DSTStatus.BEGINS_TODAY, LeapSecondWarning.NONE),
        (datetime(2024, 7, 4, 23, 59, tzinfo=timezone.utc), 5, DSTStatus.IN_EFFECT, LeapSecondWarning.NONE),
        (datetime(2024, 11, 3, 18, 22, tzinfo=timezone.utc), 0, DSTStatus.ENDS_TODAY, LeapSecondWarning.NONE),
        (datetime(2025, 6, 30, 23, 58, tzinfo=timezone.utc), -2, DSTStatus.IN_EFFECT, LeapSecondWarning.POSITIVE),
        (datetime(2025, 6, 30, 23, 58, tzinfo=timezone.utc), 2, DSTStatus.IN_EFFECT, LeapSecondWarning.NEGATIVE),
        (datetime(2026, 12, 9, 13, 6, tzinfo=timezone.utc), -1, DSTStatus.NOT_IN_EFFECT, LeapSecondWarning.NONE),
        # 6-minute Extended Tracking Mode frames (:10..:15 and :40..:45)
        (datetime(2026, 12, 9, 13, 10, tzinfo=timezone.utc), 0, DSTStatus.NOT_IN_EFFECT, LeapSecondWarning.NONE),
        (datetime(2026, 12, 9, 13, 13, tzinfo=timezone.utc), 0, DSTStatus.NOT_IN_EFFECT, LeapSecondWarning.NONE),
        (datetime(2026, 12, 9, 13, 15, tzinfo=timezone.utc), 0, DSTStatus.NOT_IN_EFFECT, LeapSecondWarning.NONE),
        (datetime(2026, 7, 15, 8, 40, tzinfo=timezone.utc), 0, DSTStatus.IN_EFFECT, LeapSecondWarning.NONE),
        (datetime(2026, 7, 15, 8, 45, tzinfo=timezone.utc), 0, DSTStatus.IN_EFFECT, LeapSecondWarning.NONE),
    ],
)
def test_bit_exact_match_against_nist_reference(
    dt: datetime,
    dut1_tenths: int,
    dst: DSTStatus,
    ls: LeapSecondWarning,
) -> None:
    ours = encode_wwvb_frame(dt, dut1_tenths=dut1_tenths, dst_status=dst, leap_second=ls)
    dst_bits = (dst.bit57 << 1) | dst.bit58

    ref_min = wwvb.WWVBMinute(
        year=dt.year,
        days=dt.timetuple().tm_yday,
        hour=dt.hour,
        minute=dt.minute,
        dst=dst_bits,
        ut1=dut1_tenths * 100,
        ls=ls != LeapSecondWarning.NONE,
        ly=ours.leap_year,
    )
    ref_tc = ref_min.as_timecode()
    ref_am = "".join(
        "M"
        if x == wwvb.AmplitudeModulation.MARK
        else ("1" if x == wwvb.AmplitudeModulation.ONE else "0")
        for x in ref_tc.am[:60]
    )
    ref_pm = "".join("1" if x else "0" for x in ref_tc.phase[:60])

    assert ours.am_string == ref_am
    assert ours.pm_string == ref_pm


def test_sync_word_and_markers() -> None:
    frame = encode_wwvb_frame(datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc))
    assert not frame.pm_extended_mode
    for s in (0, 9, 19, 29, 39, 49, 59):
        assert frame.bits[s].am_symbol == AMSymbol.MARK
        assert frame.bits[s].am_drop_s == pytest.approx(0.8)
    assert tuple(frame.bits[i].pm_bit for i in range(13)) == SYNC_T_BITS
    assert frame.bits[59].pm_bit == 0


def test_signal_state_am_and_pm_100ms_offset() -> None:
    # At second 2 of regular frame: sync_T[1]=0, sync_T[2]=1 => PM flips 0->1 at +0.100s!
    frame = encode_wwvb_frame(datetime(2026, 1, 1, 0, 20, tzinfo=timezone.utc))
    # Minute 20 => M20 (second 2) is ONE => 0.5s AM drop
    assert frame.bits[2].am_symbol == AMSymbol.ONE
    assert frame.bits[1].pm_bit == 0
    assert frame.bits[2].pm_bit == 1

    # Before +0.100s: AM is low, PM still holds previous second (0 deg)
    amp, is_low, phase, pm_bit = frame.signal_state(2, 0.050, am_depth_db=17.0)
    assert is_low is True
    assert amp == pytest.approx(10.0 ** (-17.0 / 20.0), rel=1e-4)
    assert phase == 0.0
    assert pm_bit == 0

    # At +0.150s: AM still low (< 0.5s), PM has flipped to 180 deg!
    amp, is_low, phase, pm_bit = frame.signal_state(2, 0.150, am_depth_db=17.0)
    assert is_low is True
    assert phase == 180.0
    assert pm_bit == 1

    # At +0.550s: AM recovered to 0 dB (1.0), PM stays 180 deg
    amp, is_low, phase, pm_bit = frame.signal_state(2, 0.550, am_depth_db=17.0)
    assert is_low is False
    assert amp == pytest.approx(1.0)
    assert phase == 180.0


def test_us_dst_schedule() -> None:
    assert us_dst_status_for_utc(datetime(2026, 2, 1, 0, 0, tzinfo=timezone.utc)) == DSTStatus.NOT_IN_EFFECT
    assert us_dst_status_for_utc(datetime(2026, 3, 8, 12, 0, tzinfo=timezone.utc)) == DSTStatus.BEGINS_TODAY
    assert us_dst_status_for_utc(datetime(2026, 7, 1, 12, 0, tzinfo=timezone.utc)) == DSTStatus.IN_EFFECT
    assert us_dst_status_for_utc(datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)) == DSTStatus.ENDS_TODAY
    assert us_dst_status_for_utc(datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)) == DSTStatus.NOT_IN_EFFECT
