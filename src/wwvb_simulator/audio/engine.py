"""Real-time PortAudio/sounddevice WWVB signal synthesizer.

Supports:
- Audible monitor tone (configurable Hz, e.g. 600 Hz / 1 kHz)
- Sub-harmonic square carriers:
    * 20 kHz (3rd harmonic = 60 kHz; 180 deg @ 60 kHz => 60 deg @ 20 kHz)
    * 12 kHz (5th harmonic = 60 kHz; 180 deg @ 60 kHz => 36 deg @ 12 kHz)
- Direct 60 kHz sine carrier (requires 192 kHz capable DAC)
- External Modulation Baseband (Stereo: L = AM envelope, R = PM BPSK key)
"""

from __future__ import annotations

import math
import threading
import wave
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Callable

import numpy as np

from wwvb_simulator.wwvb.encoder import (
    DEFAULT_AM_DEPTH_DB,
    PM_TRANSITION_OFFSET_S,
    WWVBFrame,
)


class AudioMode(Enum):
    AUDIBLE_MONITOR = ("audible", "Audible Monitor (Sine)", 1000.0, 1, 48000)
    SUBHARMONIC_20KHZ = ("sub20k", "Sub-Harmonic 20 kHz (3rd -> 60 kHz Sq)", 20000.0, 3, 96000)
    SUBHARMONIC_12KHZ = ("sub12k", "Sub-Harmonic 12 kHz (5th -> 60 kHz Sq)", 12000.0, 5, 48000)
    DIRECT_60KHZ = ("direct60k", "Direct 60 kHz Carrier (192 kHz DAC)", 60000.0, 1, 192000)
    EXT_MOD_BASEBAND = ("extmod", "Ext. Mod Baseband (L=AM, R=PM)", 0.0, 1, 48000)

    def __init__(
        self,
        key: str,
        label: str,
        default_freq_hz: float,
        harmonic_order: int,
        recommended_sr: int,
    ) -> None:
        self.key = key
        self.label = label
        self.default_freq_hz = default_freq_hz
        self.harmonic_order = harmonic_order
        self.recommended_sr = recommended_sr


@dataclass
class AudioConfig:
    mode: AudioMode = AudioMode.AUDIBLE_MONITOR
    carrier_hz: float = 1000.0
    sample_rate: int = 48000
    device_index: int | None = None
    gain: float = 0.8
    am_depth_db: float = DEFAULT_AM_DEPTH_DB
    enable_am: bool = True
    enable_pm: bool = True
    edge_ms: float = 2.0


@dataclass(frozen=True)
class AudioDeviceInfo:
    index: int
    name: str
    max_output_channels: int
    default_samplerate: float


def list_output_devices() -> list[AudioDeviceInfo]:
    """Enumerate available PortAudio output devices safely."""
    try:
        import sounddevice as sd

        raw = sd.query_devices()
    except Exception:  # noqa: BLE001
        return []

    devices: list[AudioDeviceInfo] = []
    for idx, dev in enumerate(raw):
        if int(dev.get("max_output_channels", 0)) > 0:
            devices.append(
                AudioDeviceInfo(
                    index=idx,
                    name=str(dev.get("name", f"Device {idx}")),
                    max_output_channels=int(dev.get("max_output_channels", 2)),
                    default_samplerate=float(dev.get("default_samplerate", 48000.0)),
                )
            )
    return devices


def _smooth_step(x: np.ndarray, edge_s: float) -> np.ndarray:
    """Smooth raised-cosine step from 0 to 1 over [0, edge_s]."""
    if edge_s <= 0.0:
        return (x >= 0.0).astype(np.float64)
    u = np.clip(x / edge_s, 0.0, 1.0)
    return 0.5 - 0.5 * np.cos(np.pi * u)


def synthesize_block(
    frame: WWVBFrame,
    start_sec_in_minute: float,
    num_frames: int,
    config: AudioConfig,
    prev_minute_last_pm: int = 0,
    prev_am_state: float | None = None,
    phase_origin_sec: float = 0.0,
) -> np.ndarray:
    """Synthesize a stereo float32 audio block of shape (num_frames, 2).

    `start_sec_in_minute` is in [0.0, 60.0). Continuous carrier phase is derived
    from `phase_origin_sec + t_rel` so consecutive blocks remain phase-coherent.
    """
    sr = float(config.sample_rate)
    t_rel = np.arange(num_frames, dtype=np.float64) / sr
    t_min = (start_sec_in_minute + t_rel) % 60.0

    sec_idx = np.floor(t_min).astype(np.int32)
    sec_idx = np.clip(sec_idx, 0, len(frame.bits) - 1)
    sub = t_min - sec_idx

    # Per-second lookup arrays for vectorized synthesis
    drop_table = np.array([b.am_drop_s for b in frame.bits], dtype=np.float64)
    pm_table = np.array([b.pm_bit for b in frame.bits], dtype=np.float64)
    prev_pm_table = np.empty_like(pm_table)
    prev_pm_table[0] = float(prev_minute_last_pm)
    prev_pm_table[1:] = pm_table[:-1]

    am_low = 10.0 ** (-abs(config.am_depth_db) / 20.0)
    edge_s = max(0.0, config.edge_ms / 1000.0)

    # AM envelope: drops at sub = 0.0, rises at sub = drop_s
    if config.enable_am:
        drops = drop_table[sec_idx]
        # Drop transition near 0.000 s (1 -> am_low) and rise transition near drop_s (am_low -> 1)
        fall = 1.0 - _smooth_step(sub, edge_s)
        rise = _smooth_step(sub - drops, edge_s)
        # During [0, drop_s), envelope goes from 1 -> am_low; at drop_s goes back to 1
        high_frac = np.clip(fall + rise, 0.0, 1.0)
        envelope = am_low + (1.0 - am_low) * high_frac
    else:
        envelope = np.ones(num_frames, dtype=np.float64)

    # PM bit: holds prev_pm before 0.100 s, transitions to cur_pm at 0.100 s
    if config.enable_pm:
        cur_pm = pm_table[sec_idx]
        prv_pm = prev_pm_table[sec_idx]
        pm_blend = _smooth_step(sub - PM_TRANSITION_OFFSET_S, edge_s)
        pm_val = prv_pm + (cur_pm - prv_pm) * pm_blend  # 0.0 -> 1.0
    else:
        pm_val = np.zeros(num_frames, dtype=np.float64)

    gain = float(np.clip(config.gain, 0.0, 1.0))

    if config.mode == AudioMode.EXT_MOD_BASEBAND:
        # Left = AM envelope mapped to [-1, +1] (full power = +1.0, reduced = -1.0 when AM enabled)
        # Right = PM BPSK key (-1.0 for 0 deg, +1.0 for 180 deg)
        if config.enable_am:
            # Map [am_low, 1.0] -> [-1.0, +1.0] for full external AM modulation swing
            norm_am = (envelope - am_low) / max(1e-6, 1.0 - am_low)
            left = (2.0 * norm_am - 1.0) * gain
        else:
            left = np.full(num_frames, gain, dtype=np.float64)
        right = (2.0 * pm_val - 1.0) * gain
        out = np.column_stack((left, right)).astype(np.float32)
        return out

    # Carrier frequency selection
    if config.mode == AudioMode.AUDIBLE_MONITOR:
        freq = max(50.0, min(sr * 0.45, float(config.carrier_hz)))
        harmonic = 1
        use_square = False
    elif config.mode == AudioMode.SUBHARMONIC_20KHZ:
        freq = 20000.0
        harmonic = 3
        use_square = True
    elif config.mode == AudioMode.SUBHARMONIC_12KHZ:
        freq = 12000.0
        harmonic = 5
        use_square = True
    else:  # DIRECT_60KHZ
        freq = 60000.0
        harmonic = 1
        use_square = False

    # Phase shift at fundamental needed for 180 deg (pi rad) at the N-th harmonic = pi / N
    phase_shift_rad = (math.pi / float(harmonic)) * pm_val
    phase = 2.0 * math.pi * freq * (phase_origin_sec + t_rel) + phase_shift_rad

    if use_square:
        # Square wave maximizes odd harmonics (3rd @ 60 kHz for 20 kHz, 5th @ 60 kHz for 12 kHz)
        # Small +1e-9 offset prevents IEEE-754 boundary jitter when phase lands on exact multiples of pi
        carrier = np.where(np.mod(phase + 1e-9, 2.0 * math.pi) < math.pi, 1.0, -1.0)
    else:
        carrier = np.sin(phase)

    mono = (carrier * envelope * gain).astype(np.float32)
    return np.column_stack((mono, mono))


def export_minute_wav(
    frame: WWVBFrame,
    output_path: str | Path,
    config: AudioConfig,
    duration_s: float = 60.0,
) -> Path:
    """Render a full WWVB frame (default 60 s) to a 16-bit PCM stereo WAV file."""
    path = Path(output_path)
    sr = int(config.sample_rate)
    total_samples = int(round(sr * duration_s))
    chunk = sr  # 1 second per chunk keeps memory small

    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        written = 0
        while written < total_samples:
            n = min(chunk, total_samples - written)
            start_s = (written / float(sr)) % 60.0
            block = synthesize_block(
                frame=frame,
                start_sec_in_minute=start_s,
                num_frames=n,
                config=config,
                phase_origin_sec=written / float(sr),
            )
            pcm16 = np.clip(block * 32767.0, -32768.0, 32767.0).astype("<i2")
            wf.writeframes(pcm16.tobytes())
            written += n

    return path


class AudioOutputEngine:
    """Continuous real-time PortAudio output stream driven by a time/frame provider."""

    def __init__(
        self,
        frame_and_time_provider: Callable[[], tuple[WWVBFrame, float, float]],
    ) -> None:
        """Args:
        frame_and_time_provider: Callable returning
            (active_wwvb_frame, seconds_into_minute [0..60), continuous_epoch_seconds).
        """
        self._provider = frame_and_time_provider
        self._lock = threading.Lock()
        self._config = AudioConfig()
        self._stream = None
        self._running = False
        self._last_error = ""
        self._sample_cursor = 0

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._running

    @property
    def last_error(self) -> str:
        with self._lock:
            return self._last_error

    @property
    def config(self) -> AudioConfig:
        with self._lock:
            return AudioConfig(**self._config.__dict__)

    def update_config(self, config: AudioConfig) -> None:
        """Update config; restarts stream if device or sample rate changed while running."""
        restart = False
        with self._lock:
            need_restart = (
                self._running
                and (
                    config.sample_rate != self._config.sample_rate
                    or config.device_index != self._config.device_index
                )
            )
            self._config = AudioConfig(**config.__dict__)
            restart = need_restart
        if restart:
            self.stop()
            self.start()

    def start(self, config: AudioConfig | None = None) -> tuple[bool, str]:
        """Start real-time audio playback. Returns (success, message)."""
        if config is not None:
            with self._lock:
                self._config = AudioConfig(**config.__dict__)

        self.stop()

        with self._lock:
            cfg = AudioConfig(**self._config.__dict__)

        if cfg.mode == AudioMode.DIRECT_60KHZ and cfg.sample_rate < 144000:
            msg = "Direct 60 kHz requires sample rate >= 144 kHz (select 192000 Hz DAC)."
            with self._lock:
                self._last_error = msg
            return False, msg

        try:
            import sounddevice as sd

            self._sample_cursor = 0
            stream = sd.OutputStream(
                samplerate=cfg.sample_rate,
                device=cfg.device_index,
                channels=2,
                dtype="float32",
                blocksize=1024,
                latency="low",
                callback=self._audio_callback,
            )
            stream.start()
            with self._lock:
                self._stream = stream
                self._running = True
                self._last_error = ""
            return True, f"Audio active @ {cfg.sample_rate} Hz ({cfg.mode.label})"
        except Exception as exc:  # noqa: BLE001
            msg = f"Audio start failed: {exc}"
            with self._lock:
                self._running = False
                self._stream = None
                self._last_error = msg
            return False, msg

    def stop(self) -> None:
        with self._lock:
            stream = self._stream
            self._stream = None
            self._running = False
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:  # noqa: BLE001
                pass

    def _audio_callback(self, outdata, frames, _time_info, _status) -> None:  # noqa: ANN001
        try:
            with self._lock:
                cfg = self._config
            frame, sec_in_min, _epoch_s = self._provider()
            phase_origin = self._sample_cursor / float(cfg.sample_rate)
            block = synthesize_block(
                frame=frame,
                start_sec_in_minute=sec_in_min,
                num_frames=frames,
                config=cfg,
                phase_origin_sec=phase_origin,
            )
            self._sample_cursor += frames
            outdata[:] = block
        except Exception:  # noqa: BLE001
            outdata.fill(0.0)
