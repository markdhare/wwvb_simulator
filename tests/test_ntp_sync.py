"""Tests for RFC 5905 SNTP parsing and monotonic-disciplined clock."""

from __future__ import annotations

import struct

import pytest

from wwvb_simulator.wwvb.ntp_sync import (
    NTPDisciplinedClock,
    _encode_ntp_timestamp,
    parse_sntp_response,
)


def _build_sntp_packet(t2: float, t3: float, stratum: int = 1, ref_id: bytes = b"NIST") -> bytes:
    pkt = bytearray(48)
    # LI=0, VN=4, Mode=4 (server) => 0x24
    pkt[0] = 0x24
    pkt[1] = stratum
    pkt[12:16] = ref_id.ljust(4, b"\x00")[:4]
    t2_s, t2_f = _encode_ntp_timestamp(t2)
    t3_s, t3_f = _encode_ntp_timestamp(t3)
    struct.pack_into("!IIII", pkt, 32, t2_s, t2_f, t3_s, t3_f)
    return bytes(pkt)


def test_parse_sntp_offset_and_rtt() -> None:
    # Local clock is 250 ms behind true server time; network RTT is 20 ms
    t1 = 1_750_000_000.000
    t2 = 1_750_000_000.260  # server rx (+0.250 offset + 0.010 half-RTT)
    t3 = 1_750_000_000.262  # server tx (2 ms server processing)
    t4 = 1_750_000_000.022  # local rx

    pkt = _build_sntp_packet(t2, t3, stratum=1, ref_id=b"NIST")
    offset_s, rtt_s, stratum, ref_id = parse_sntp_response(pkt, t1, t4)

    assert offset_s == pytest.approx(0.250, abs=1e-5)
    assert rtt_s == pytest.approx(0.020, abs=1e-5)
    assert stratum == 1
    assert ref_id == "NIST"


def test_parse_sntp_rejects_kod() -> None:
    pkt = _build_sntp_packet(1_750_000_000.0, 1_750_000_000.0, stratum=0, ref_id=b"RATE")
    with pytest.raises(ValueError, match="Kiss-o'-Death"):
        parse_sntp_response(pkt, 1_750_000_000.0, 1_750_000_000.01)


def test_disciplined_clock_returns_utc_without_sync() -> None:
    clk = NTPDisciplinedClock()
    assert not clk.status.synchronized
    t1 = clk.now_timestamp()
    t2 = clk.now_timestamp()
    assert t2 >= t1
