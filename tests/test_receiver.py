"""End-to-end tests for acoustic WWVB demodulator, AM+PM Hamming decoder, and receiver GUI."""

from __future__ import annotations

import math
import os
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

from wwvb_simulator.audio.engine import AudioConfig, AudioMode, synthesize_block
from wwvb_simulator.receiver.decoder import (
    WWVBStreamDecoder,
    decode_am_frame,
    decode_pm_frame,
)
from wwvb_simulator.receiver.dsp import (
    DemodConfig,
    DemodMode,
    WWVBAcousticDemodulator,
)
from wwvb_simulator.wwvb.encoder import DSTStatus, LeapSecondWarning, encode_wwvb_frame


def _simulate_acoustic_tx_to_rx(
    start_minute_utc: datetime,
    carrier_hz: float,
    freq_drift_hz: float = 0.0,
    noise_sigma: float = 0.04,
    phase_rot_rad: float = 0.0,
    invert_polarity: bool = False,
    enable_am: bool = True,
    enable_pm: bool = True,
    demod_mode: DemodMode = DemodMode.AM_AND_PM,
    pc_clock_error_s: float = 0.250,
    start_offset_s: float = 52.37,
    total_duration_s: float = 78.0,
) -> tuple[WWVBStreamDecoder, WWVBAcousticDemodulator]:
    """Synthesize multi-minute WWVB audio across a simulated noisy acoustic channel into RX."""
    sr = 48000
    tx_cfg = AudioConfig(
        mode=AudioMode.AUDIBLE_MONITOR,
        carrier_hz=carrier_hz + freq_drift_hz,
        sample_rate=sr,
        gain=0.8,
        am_depth_db=17.0,
        enable_am=enable_am,
        enable_pm=enable_pm,
        edge_ms=4.0,
    )
    rx_cfg = DemodConfig(
        carrier_hz=carrier_hz,
        bandwidth_hz=40.0,
        sample_rate=sr,
        mode=demod_mode,
    )
    decoder = WWVBStreamDecoder(demod_mode)
    demod = WWVBAcousticDemodulator(on_second=decoder.push_second)
    demod.update_config(rx_cfg)

    rng = np.random.default_rng(42)
    chunk_samples = 2400  # 50 ms audio callbacks
    total_samples = int(total_duration_s * sr)
    base_true_unix = start_minute_utc.timestamp()

    frame_cache: dict[int, object] = {}

    def get_frame(min_idx: int):
        if min_idx not in frame_cache:
            dt = start_minute_utc + timedelta(minutes=min_idx)
            frame_cache[min_idx] = encode_wwvb_frame(
                dt,
                dut1_tenths=-2,
                dst_status=DSTStatus.NOT_IN_EFFECT,
                leap_second=LeapSecondWarning.NONE,
                allow_extended_pm=False,
            )
        return frame_cache[min_idx]

    cursor = 0
    while cursor < total_samples:
        n = min(chunk_samples, total_samples - cursor)
        t_start = start_offset_s + cursor / float(sr)
        min_idx = int(t_start // 60.0)
        sec_in_min = t_start % 60.0
        frame = get_frame(min_idx)
        block = synthesize_block(
            frame=frame,
            start_sec_in_minute=sec_in_min,
            num_frames=n,
            config=tx_cfg,
            phase_origin_sec=cursor / float(sr) + phase_rot_rad / (2.0 * math.pi * tx_cfg.carrier_hz),
        )
        mono = block[:, 0].astype(np.float64)
        if invert_polarity:
            mono = -mono

        # Add out-of-band acoustic interferer (e.g. loud 240 Hz hum) + white room noise
        t_vec = (cursor + np.arange(n, dtype=np.float64)) / float(sr)
        hum = 0.25 * np.sin(2.0 * math.pi * 240.0 * t_vec)
        noise = rng.normal(0.0, noise_sigma, size=n)
        rx_audio = mono + hum + noise

        end_true_unix = base_true_unix + start_offset_s + (cursor + n) / float(sr)
        # Simulated receiver PC clock is shifted by -pc_clock_error_s relative to true UTC
        end_pc_unix = end_true_unix - pc_clock_error_s
        end_mono = 1000.0 + (cursor + n) / float(sr)
        demod.process_audio(rx_audio, end_unix_ts=end_pc_unix, end_mono_ts=end_mono)
        cursor += n

    return decoder, demod


def test_hamming_single_bit_error_correction() -> None:
    dt = datetime(2026, 12, 9, 14, 23, tzinfo=timezone.utc)
    frame = encode_wwvb_frame(dt, dst_status=DSTStatus.NOT_IN_EFFECT, allow_extended_pm=False)
    pm_bits = [b.pm_bit for b in frame.bits]

    # Corrupt a single time data bit (second 25 = time[19]) AND invert entire stream (180 deg ambiguity)
    corrupted = [1 - b for b in pm_bits]
    corrupted[25] ^= 1

    res = decode_pm_frame(corrupted)
    assert res is not None
    assert res.minute_utc == dt
    assert res.ecc_corrected == 1
    assert res.pm_inverted is True


def test_am_frame_decode_roundtrip() -> None:
    dt = datetime(2024, 3, 10, 8, 42, tzinfo=timezone.utc)
    frame = encode_wwvb_frame(
        dt,
        dut1_tenths=-4,
        dst_status=DSTStatus.BEGINS_TODAY,
        leap_second=LeapSecondWarning.NONE,
    )
    res = decode_am_frame([b.am_symbol for b in frame.bits])
    assert res is not None
    assert res.minute_utc == dt
    assert res.dut1_tenths == -4
    assert res.dst_status == DSTStatus.BEGINS_TODAY
    assert res.leap_year is True


def test_end_to_end_audible_1khz_am_and_bpsk_lock() -> None:
    start_min = datetime(2026, 12, 9, 14, 20, tzinfo=timezone.utc)
    dec, demod = _simulate_acoustic_tx_to_rx(
        start_minute_utc=start_min,
        carrier_hz=1000.0,
        freq_drift_hz=1.2,  # +1.2 Hz crystal mismatch
        noise_sigma=0.06,
        phase_rot_rad=2.1,
        invert_polarity=True,
        pc_clock_error_s=0.320,
        start_offset_s=51.43,
        total_duration_s=75.0,
    )
    st = dec.state
    assert demod.snapshot().tick_locked is True
    assert st.locked is True
    assert st.am_locked is True
    assert st.pm_locked is True
    assert st.sources_agree is True
    # Minute 14:21 completed at offset 120.0 s (start 51.43 + 75.0 = 126.43 s)
    assert st.last_decoded_minute_utc == datetime(2026, 12, 9, 14, 21, tzinfo=timezone.utc)
    assert st.dut1_tenths == -2
    # Clock offset accuracy should be within +/- 25 ms despite noise, hum, and 1.2 Hz drift!
    assert st.pc_offset_s == pytest.approx(0.320, abs=0.025)


def test_end_to_end_near_ultrasonic_18500hz_lock() -> None:
    start_min = datetime(2026, 7, 4, 20, 30, tzinfo=timezone.utc)
    dec, demod = _simulate_acoustic_tx_to_rx(
        start_minute_utc=start_min,
        carrier_hz=18500.0,
        freq_drift_hz=-2.5,  # -2.5 Hz speaker/mic crystal mismatch at 18.5 kHz
        noise_sigma=0.05,
        phase_rot_rad=0.9,
        pc_clock_error_s=-0.180,
        start_offset_s=53.21,
        total_duration_s=73.0,
    )
    st = dec.state
    assert demod.snapshot().tick_locked is True
    assert st.locked is True
    assert st.am_locked is True
    assert st.pm_locked is True
    assert st.sources_agree is True
    assert st.last_decoded_minute_utc == datetime(2026, 7, 4, 20, 31, tzinfo=timezone.utc)
    assert st.pc_offset_s == pytest.approx(-0.180, abs=0.025)


def test_receiver_gui_smoke() -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from wwvb_simulator.receiver.window import WWVBReceiverWindow

    app = QApplication.instance() or QApplication([])
    win = WWVBReceiverWindow()
    win.show()
    app.processEvents()
    win._tick_ui()
    win.close()
    app.processEvents()
