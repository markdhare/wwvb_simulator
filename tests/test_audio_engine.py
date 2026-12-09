"""Tests for real-time WWVB audio synthesizer (AM depth, BPSK phase, sub-harmonics, WAV export)."""

from __future__ import annotations

import wave
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pytest

from wwvb_simulator.audio.engine import (
    AudioConfig,
    AudioMode,
    export_minute_wav,
    synthesize_block,
)
from wwvb_simulator.wwvb.encoder import encode_wwvb_frame


def test_audible_monitor_am_depth_and_phase_inversion() -> None:
    # Minute 20 => second 2 has AM=ONE (0.5s drop), PM flips 0->1 at +0.100s
    frame = encode_wwvb_frame(datetime(2026, 1, 1, 0, 20, tzinfo=timezone.utc))
    cfg = AudioConfig(
        mode=AudioMode.AUDIBLE_MONITOR,
        carrier_hz=1000.0,
        sample_rate=48000,
        gain=1.0,
        am_depth_db=17.0,
        enable_am=True,
        enable_pm=True,
        edge_ms=0.0,
    )
    block = synthesize_block(frame, start_sec_in_minute=2.0, num_frames=48000, config=cfg)
    mono = block[:, 0]

    # RMS during low interval [0.15s..0.45s] vs high interval [0.55s..0.95s]
    low_rms = float(np.sqrt(np.mean(mono[int(0.15 * 48000) : int(0.45 * 48000)] ** 2)))
    high_rms = float(np.sqrt(np.mean(mono[int(0.55 * 48000) : int(0.95 * 48000)] ** 2)))
    ratio_db = 20.0 * np.log10(high_rms / low_rms)
    assert ratio_db == pytest.approx(17.0, abs=0.1)

    # Phase check: compare [0.02s..0.08s] (PM=0) vs [0.12s..0.18s] (PM=1) -> exact 180 deg inversion
    seg_before = mono[int(0.02 * 48000) : int(0.08 * 48000)]
    seg_after = mono[int(0.12 * 48000) : int(0.18 * 48000)]
    corr = float(np.mean(seg_before * seg_after)) / (
        float(np.std(seg_before)) * float(np.std(seg_after))
    )
    assert corr == pytest.approx(-1.0, abs=0.02)


def test_subharmonic_20khz_third_harmonic_inverts_at_60khz() -> None:
    # Verify that a 60 deg phase shift of a 20 kHz square wave produces 180 deg phase shift at 60 kHz!
    frame = encode_wwvb_frame(datetime(2026, 1, 1, 0, 20, tzinfo=timezone.utc))
    sr = 240000  # High analysis SR to cleanly measure 60 kHz 3rd harmonic via FFT
    cfg = AudioConfig(
        mode=AudioMode.SUBHARMONIC_20KHZ,
        sample_rate=sr,
        gain=1.0,
        enable_am=False,
        enable_pm=True,
        edge_ms=0.0,
    )
    block = synthesize_block(frame, start_sec_in_minute=2.0, num_frames=int(0.25 * sr), config=cfg)
    mono = block[:, 0]

    n = 24000  # 0.1 s window => exact bin at 60 kHz (bin 6000)
    seg0 = mono[0:n]  # PM = 0 (before 0.1s)
    seg1 = mono[int(0.12 * sr) : int(0.12 * sr) + n]  # PM = 1 (after 0.1s)

    spec0 = np.fft.rfft(seg0)
    spec1 = np.fft.rfft(seg1)
    bin_60k = int(60000 * n / sr)

    # Confirm strong 3rd harmonic energy at 60 kHz and ~180 deg phase difference
    assert np.abs(spec0[bin_60k]) > 1000.0
    phase_diff = np.angle(spec1[bin_60k] / spec0[bin_60k])
    assert abs(abs(phase_diff) - np.pi) < 0.05


def test_direct_60khz_carrier_peak() -> None:
    frame = encode_wwvb_frame(datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc))
    sr = 192000
    cfg = AudioConfig(
        mode=AudioMode.DIRECT_60KHZ,
        sample_rate=sr,
        gain=1.0,
        enable_am=False,
        enable_pm=False,
    )
    block = synthesize_block(frame, start_sec_in_minute=0.0, num_frames=19200, config=cfg)
    freqs = np.fft.rfftfreq(len(block), 1.0 / sr)
    mag = np.abs(np.fft.rfft(block[:, 0]))
    peak_hz = float(freqs[int(np.argmax(mag))])
    assert peak_hz == pytest.approx(60000.0, abs=10.0)


def test_export_wav(tmp_path: Path) -> None:
    frame = encode_wwvb_frame(datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc))
    cfg = AudioConfig(mode=AudioMode.AUDIBLE_MONITOR, sample_rate=16000)
    out = export_minute_wav(frame, tmp_path / "test_wwvb.wav", cfg, duration_s=2.0)
    assert out.exists()
    with wave.open(str(out), "rb") as wf:
        assert wf.getnchannels() == 2
        assert wf.getframerate() == 16000
        assert wf.getnframes() == 32000
