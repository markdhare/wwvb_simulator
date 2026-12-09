"""Real-time band-limited I/Q acoustic demodulator for WWVB AM and BPSK signals.

Designed for PC-speaker to PC-microphone time transfer at audible frequencies
(e.g., 600 Hz - 2 kHz) or near-ultrasonic frequencies (17 - 19.5 kHz @ 48 kHz SR).

Signal processing chain:
1. Quadrature downconversion at selectable `carrier_hz` (plus out-of-band noise ref channel).
2. Two-stage decimation to 200 Hz -> complex 2-pole low-pass filter (+/- bw_hz) -> 100 Hz (10 ms/tick).
3. Exponentially-averaged 1.000 s edge-correlator locks onto the exact top-of-second boundary
   (using the guaranteed 0.000 s AM falling edge, or +0.100 s BPSK phase transition in PM-only mode).
4. Adaptive 3-template matched filter classifies AM symbols ('0'=200ms, '1'=500ms, 'M'=800ms).
5. Decision-directed 2nd-order BPSK Costas loop tracks residual carrier frequency offset (+/- 15 Hz)
   and extracts coherent soft BPSK bits (180-deg ambiguity resolved by the frame decoder's sync_T).
"""

from __future__ import annotations

import math
import threading
import time
from collections import deque
from dataclasses import dataclass
from enum import Enum
from typing import Callable

import numpy as np

from wwvb_simulator.wwvb.encoder import AMSymbol

BASEBAND_RATE_HZ = 100  # 10.0 ms per baseband sample
INTERMEDIATE_RATE_HZ = 200  # 5.0 ms per intermediate sample


class DemodMode(Enum):
    AM_AND_PM = ("am_pm", "AM + BPSK (Dual)")
    AM_ONLY = ("am", "AM Only (PWM)")
    PM_ONLY = ("pm", "BPSK Only (Phase)")

    def __init__(self, key: str, label: str) -> None:
        self.key = key
        self.label = label


@dataclass
class DemodConfig:
    carrier_hz: float = 1000.0
    bandwidth_hz: float = 40.0
    sample_rate: int = 48000
    device_index: int | None = None
    mode: DemodMode = DemodMode.AM_AND_PM


@dataclass(frozen=True)
class AudioInputDeviceInfo:
    index: int
    name: str
    max_input_channels: int
    default_samplerate: float


@dataclass(frozen=True)
class DemodulatedSecond:
    """One completed 1.000 s WWVB symbol pair aligned to the locked 1 Hz tick."""

    end_unix_ts: float
    end_mono_ts: float
    am_symbol: AMSymbol
    am_confidence: float
    pm_bit: int
    pm_soft: float
    snr_db: float
    carrier_offset_hz: float


@dataclass(frozen=True)
class DemodSnapshot:
    """UI telemetry snapshot exported at ~25-30 Hz."""

    listening: bool
    carrier_detected: bool
    tick_locked: bool
    snr_db: float
    carrier_offset_hz: float
    env_high: float
    env_low: float
    tick_bin: int
    subsecond_s: float
    envelope_trace: tuple[float, ...]  # Last 2.0 s (200 samples @ 100 Hz)
    bpsk_i_trace: tuple[float, ...]  # Last 2.0 s Costas I-channel (200 samples)
    tick_marks: tuple[int, ...]  # Indices in trace where locked 1 Hz ticks occurred
    last_error: str = ""


def list_input_devices() -> list[AudioInputDeviceInfo]:
    """Enumerate available PortAudio microphone / line-in devices safely."""
    try:
        import sounddevice as sd

        raw = sd.query_devices()
    except Exception:  # noqa: BLE001
        return []

    devices: list[AudioInputDeviceInfo] = []
    for idx, dev in enumerate(raw):
        if int(dev.get("max_input_channels", 0)) > 0:
            devices.append(
                AudioInputDeviceInfo(
                    index=idx,
                    name=str(dev.get("name", f"Input {idx}")),
                    max_input_channels=int(dev.get("max_input_channels", 1)),
                    default_samplerate=float(dev.get("default_samplerate", 48000.0)),
                )
            )
    return devices


def _build_am_templates() -> dict[AMSymbol, np.ndarray]:
    """Ideal normalized 100-sample AM envelope templates with edge guard masks."""
    templates: dict[AMSymbol, np.ndarray] = {}
    for sym, drop_bins in ((AMSymbol.ZERO, 20), (AMSymbol.ONE, 50), (AMSymbol.MARK, 80)):
        t = np.ones(BASEBAND_RATE_HZ, dtype=np.float64)
        t[:drop_bins] = 0.0
        templates[sym] = t
    return templates


_AM_TEMPLATES = _build_am_templates()


class WWVBAcousticDemodulator:
    """Real-time band-limited I/Q acoustic demodulator with PortAudio input."""

    def __init__(
        self,
        on_second: Callable[[DemodulatedSecond], None] | None = None,
    ) -> None:
        self._on_second = on_second
        self._lock = threading.Lock()
        self._config = DemodConfig()
        self._stream = None
        self._running = False
        self._last_error = ""

        # DSP state (reset on config change / start)
        self._reset_dsp_state()

    def _reset_dsp_state(self) -> None:
        self._sample_cursor: int = 0
        self._partial_audio = np.empty(0, dtype=np.float64)

        # Two-pole cascaded single-pole complex LPF state at 200 Hz
        self._lpf1: complex = 0j
        self._lpf2: complex = 0j
        self._noise_lpf: complex = 0j
        self._decim2_toggle: int = 0

        # Baseband 100 Hz rolling buffers
        self._bb_index: int = 0
        self._bb_env: deque[float] = deque([0.0] * 250, maxlen=250)
        self._bb_iq: deque[complex] = deque([0j] * 250, maxlen=250)
        self._bb_i_rot: deque[float] = deque([0.0] * 250, maxlen=250)
        self._bb_tick_flags: deque[bool] = deque([False] * 250, maxlen=250)

        # Noise / SNR power tracking
        self._sig_pow_ema: float = 1e-10
        self._noise_pow_ema: float = 1e-10
        self._snr_db: float = -20.0
        self._carrier_detected: bool = False

        # 1.000 s timing correlator (100 bins = 10 ms resolution)
        self._edge_hist = np.zeros(BASEBAND_RATE_HZ, dtype=np.float64)
        self._tick_bin: int = 0
        self._tick_locked: bool = False
        self._tick_lock_count: int = 0
        self._last_emitted_bb_idx: int = -100
        self._env_high: float = 1e-4
        self._env_low: float = 0.0

        # 2nd-order BPSK Costas loop (at 100 Hz baseband rate)
        self._costas_phase: float = 0.0
        self._costas_freq: float = 0.0  # rad / baseband_sample
        self._costas_alpha: float = 0.14
        self._costas_beta: float = 0.008

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._running

    @property
    def config(self) -> DemodConfig:
        with self._lock:
            return DemodConfig(**self._config.__dict__)

    def update_config(self, config: DemodConfig) -> None:
        restart = False
        with self._lock:
            need_restart = self._running and (
                config.sample_rate != self._config.sample_rate
                or config.device_index != self._config.device_index
            )
            freq_or_bw_changed = (
                abs(config.carrier_hz - self._config.carrier_hz) > 0.01
                or abs(config.bandwidth_hz - self._config.bandwidth_hz) > 0.01
                or config.mode != self._config.mode
            )
            self._config = DemodConfig(**config.__dict__)
            if freq_or_bw_changed and not need_restart:
                self._reset_dsp_state()
            restart = need_restart
        if restart:
            self.stop()
            self.start()

    def start(self, config: DemodConfig | None = None) -> tuple[bool, str]:
        if config is not None:
            with self._lock:
                self._config = DemodConfig(**config.__dict__)
        self.stop()

        with self._lock:
            cfg = DemodConfig(**self._config.__dict__)
            self._reset_dsp_state()

        if cfg.carrier_hz >= cfg.sample_rate * 0.47:
            msg = f"Carrier {cfg.carrier_hz:.0f} Hz exceeds Nyquist for {cfg.sample_rate} Hz sample rate."
            with self._lock:
                self._last_error = msg
            return False, msg

        try:
            import sounddevice as sd

            block = max(240, cfg.sample_rate // 40)  # ~25 ms audio chunks
            stream = sd.InputStream(
                samplerate=cfg.sample_rate,
                device=cfg.device_index,
                channels=1,
                dtype="float32",
                blocksize=block,
                latency="low",
                callback=self._audio_callback,
            )
            stream.start()
            with self._lock:
                self._stream = stream
                self._running = True
                self._last_error = ""
            return True, f"Listening @ {cfg.carrier_hz:.0f} Hz (±{cfg.bandwidth_hz:.0f} Hz, SR {cfg.sample_rate})"
        except Exception as exc:  # noqa: BLE001
            msg = f"Mic start failed: {exc}"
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

    def _audio_callback(self, indata, frames, _time_info, _status) -> None:  # noqa: ANN001
        now_unix = time.time()
        now_mono = time.monotonic()
        mono = np.asarray(indata[:, 0], dtype=np.float64)
        self.process_audio(mono, end_unix_ts=now_unix, end_mono_ts=now_mono)

    def process_audio(
        self,
        samples: np.ndarray,
        end_unix_ts: float | None = None,
        end_mono_ts: float | None = None,
    ) -> list[DemodulatedSecond]:
        """Feed a chunk of mono audio into the demodulator. Returns any completed seconds."""
        if end_unix_ts is None:
            end_unix_ts = time.time()
        if end_mono_ts is None:
            end_mono_ts = time.monotonic()

        emitted: list[DemodulatedSecond] = []

        with self._lock:
            cfg = self._config
            sr = int(cfg.sample_rate)
            step200 = max(1, sr // INTERMEDIATE_RATE_HZ)

            if self._partial_audio.size > 0:
                buf = np.concatenate((self._partial_audio, np.asarray(samples, dtype=np.float64)))
            else:
                buf = np.asarray(samples, dtype=np.float64)

            n_blocks = buf.size // step200
            if n_blocks == 0:
                self._partial_audio = buf
                return emitted

            usable = buf[: n_blocks * step200]
            self._partial_audio = buf[n_blocks * step200 :]

            # Vectorized quadrature downconversion for carrier + out-of-band noise reference
            idx = np.arange(usable.size, dtype=np.float64) + float(self._sample_cursor)
            self._sample_cursor += usable.size

            phase_sig = (-2.0 * math.pi * cfg.carrier_hz / float(sr)) * idx
            mixed_sig = usable * np.exp(1j * phase_sig)

            # Noise reference channel offset by +350 Hz (or -350 Hz near Nyquist)
            noise_hz = cfg.carrier_hz + 350.0 if (cfg.carrier_hz + 450.0) < sr * 0.48 else max(150.0, cfg.carrier_hz - 350.0)
            phase_noise = (-2.0 * math.pi * noise_hz / float(sr)) * idx
            mixed_noise = usable * np.exp(1j * phase_noise)

            # Stage 1 boxcar decimation to 200 Hz (5 ms/sample)
            sig200 = mixed_sig.reshape(n_blocks, step200).mean(axis=1)
            noise200 = mixed_noise.reshape(n_blocks, step200).mean(axis=1)

            # 2-pole complex low-pass coefficient at 200 Hz for desired bandwidth
            bw = max(10.0, min(90.0, float(cfg.bandwidth_hz)))
            lpf_a = 1.0 - math.exp(-2.0 * math.pi * bw / float(INTERMEDIATE_RATE_HZ))

            # Time stamp of each 200 Hz block end
            total_dur_s = (n_blocks * step200) / float(sr)
            start_unix = end_unix_ts - total_dur_s
            start_mono = end_mono_ts - total_dur_s

            for b_idx in range(n_blocks):
                # 2-stage cascaded IIR low-pass (crisp stopband, ~6-10 ms step response)
                self._lpf1 += lpf_a * (complex(sig200[b_idx]) - self._lpf1)
                self._lpf2 += lpf_a * (self._lpf1 - self._lpf2)
                self._noise_lpf += lpf_a * (complex(noise200[b_idx]) - self._noise_lpf)

                self._decim2_toggle ^= 1
                if self._decim2_toggle == 0:
                    t_offset = ((b_idx + 1) * step200) / float(sr)
                    sec_evt = self._step_baseband_100hz(
                        self._lpf2,
                        self._noise_lpf,
                        tick_unix=start_unix + t_offset,
                        tick_mono=start_mono + t_offset,
                        mode=cfg.mode,
                    )
                    if sec_evt is not None:
                        emitted.append(sec_evt)

        for evt in emitted:
            if self._on_second:
                self._on_second(evt)
        return emitted

    def _step_baseband_100hz(
        self,
        z: complex,
        z_noise: complex,
        tick_unix: float,
        tick_mono: float,
        mode: DemodMode,
    ) -> DemodulatedSecond | None:
        """Process one 10 ms complex baseband sample."""
        mag = abs(z)
        sig_p = mag * mag
        noise_p = (z_noise.real * z_noise.real + z_noise.imag * z_noise.imag) + 1e-12

        # Track peak-weighted signal power vs out-of-band noise power
        if sig_p > self._sig_pow_ema:
            self._sig_pow_ema = 0.85 * self._sig_pow_ema + 0.15 * sig_p
        else:
            self._sig_pow_ema = 0.992 * self._sig_pow_ema + 0.008 * sig_p
        self._noise_pow_ema = 0.97 * self._noise_pow_ema + 0.03 * noise_p

        self._snr_db = 10.0 * math.log10(max(self._sig_pow_ema, 1e-12) / max(self._noise_pow_ema, 1e-12))
        self._carrier_detected = self._snr_db > 6.0 and self._sig_pow_ema > 1e-9

        # BPSK Costas Loop: rotate baseband sample by NCO
        nco = complex(math.cos(-self._costas_phase), math.sin(-self._costas_phase))
        rot = z * nco
        i_val = rot.real
        q_val = rot.imag

        # Update Costas loop primarily during high-power carrier intervals to stay locked through -17 dB AM drops
        amp_thresh = max(1e-6, 0.35 * self._env_high)
        if self._carrier_detected and mag >= amp_thresh:
            # Decision-directed phase error in (-pi/2, +pi/2)
            sign_i = 1.0 if i_val >= 0.0 else -1.0
            err = math.atan2(sign_i * q_val, abs(i_val) + 1e-9)
            self._costas_freq += self._costas_beta * err
            # Clamp frequency offset tracking to +/- 18 Hz
            max_rad_per_tick = 2.0 * math.pi * 18.0 / float(BASEBAND_RATE_HZ)
            self._costas_freq = max(-max_rad_per_tick, min(max_rad_per_tick, self._costas_freq))
            self._costas_phase += self._costas_freq + self._costas_alpha * err
        else:
            self._costas_phase += self._costas_freq

        self._costas_phase = (self._costas_phase + math.pi) % (2.0 * math.pi) - math.pi

        self._bb_env.append(mag)
        self._bb_iq.append(z)
        self._bb_i_rot.append(i_val)

        cur_idx = self._bb_index
        self._bb_index += 1

        # --- Update 1.000 s Second-Boundary Correlator ---
        env_arr = self._bb_env
        n_env = len(env_arr)
        if n_env >= 35 and self._carrier_detected:
            if mode == DemodMode.PM_ONLY:
                # In PM-only mode, detect BPSK phase flips (which occur at +100 ms -> shift bin back by 10)
                i_arr = self._bb_i_rot
                prev_i = sum(i_arr[n_env - 16 + j] for j in range(6)) / 6.0
                next_i = sum(i_arr[n_env - 10 + j] for j in range(6)) / 6.0
                flip_score = max(0.0, -(prev_i * next_i)) / (self._sig_pow_ema + 1e-10)
                # Edge was at (cur_idx - 10), which is +100 ms after top-of-second => top-of-second is -20
                cand_bin = (cur_idx - 20) % BASEBAND_RATE_HZ
                self._edge_hist[cand_bin] = 0.88 * self._edge_hist[cand_bin] + 0.12 * min(2.0, flip_score)
            else:
                # Crisp 50 ms falling-edge detector: high during [t-50ms, t], low during [t, t+50ms]
                # Half-wave rectified so rising edges do not inflate histogram std
                prev_hi = sum(env_arr[n_env - 12 + j] for j in range(5)) / 5.0
                next_lo = sum(env_arr[n_env - 6 + j] for j in range(5)) / 5.0
                edge_score = max(0.0, (prev_hi - next_lo) / (prev_hi + 1e-7))
                # Edge centered at cur_idx - 6 (with ~1 tick LPF group delay -> -7)
                cand_bin = (cur_idx - 7) % BASEBAND_RATE_HZ
                self._edge_hist[cand_bin] = 0.84 * self._edge_hist[cand_bin] + 0.16 * edge_score

        # Re-evaluate locked 1 Hz tick bin every 100 ms
        if cur_idx % 10 == 0 and cur_idx >= 150:
            best_bin = int(np.argmax(self._edge_hist))
            peak = float(self._edge_hist[best_bin])
            med = float(np.median(self._edge_hist))
            std = float(np.std(self._edge_hist)) + 1e-6
            z_score = (peak - med) / std

            if self._carrier_detected and z_score > 2.4 and peak > 0.08:
                # Allow small +/- 1 bin tracking jitter without dropping lock
                dist = min((best_bin - self._tick_bin) % 100, (self._tick_bin - best_bin) % 100)
                if not self._tick_locked or dist <= 2 or z_score > 4.0:
                    self._tick_bin = best_bin
                self._tick_lock_count = min(20, self._tick_lock_count + 1)
                self._tick_locked = self._tick_lock_count >= 2
            else:
                self._tick_lock_count = max(0, self._tick_lock_count - 1)
                if self._tick_lock_count == 0:
                    self._tick_locked = False

        # Check if we just crossed the locked 1.000 s boundary
        is_tick = (
            self._tick_locked
            and (cur_idx % BASEBAND_RATE_HZ) == self._tick_bin
            and (cur_idx - self._last_emitted_bb_idx) >= 85
            and len(self._bb_env) >= BASEBAND_RATE_HZ
        )
        self._bb_tick_flags.append(is_tick)

        if not is_tick:
            return None

        self._last_emitted_bb_idx = cur_idx
        sec_env = np.array(list(self._bb_env)[-BASEBAND_RATE_HZ:], dtype=np.float64)
        sec_i = np.array(list(self._bb_i_rot)[-BASEBAND_RATE_HZ:], dtype=np.float64)

        am_sym, am_conf = self._classify_am_second(sec_env)
        pm_bit, pm_soft = self._classify_pm_second(sec_i, sec_env)
        freq_off_hz = self._costas_freq * BASEBAND_RATE_HZ / (2.0 * math.pi)

        return DemodulatedSecond(
            end_unix_ts=tick_unix,
            end_mono_ts=tick_mono,
            am_symbol=am_sym,
            am_confidence=am_conf,
            pm_bit=pm_bit,
            pm_soft=pm_soft,
            snr_db=self._snr_db,
            carrier_offset_hz=freq_off_hz,
        )

    def _classify_am_second(self, sec_env: np.ndarray) -> tuple[AMSymbol, float]:
        """Adaptive 3-template matched-filter classifier for AM '0', '1', 'M'."""
        # Samples [84..98] are always full power; [3..17] are always reduced power
        hi = float(np.percentile(sec_env[82:98], 70))
        lo = float(np.percentile(sec_env[3:17], 30))
        # Smooth adaptive tracking across seconds
        if hi > 1e-7:
            self._env_high = 0.7 * self._env_high + 0.3 * hi
            self._env_low = 0.7 * self._env_low + 0.3 * min(lo, hi * 0.85)

        span = max(self._env_high - self._env_low, 1e-7)
        norm = np.clip((sec_env - self._env_low) / span, 0.0, 1.0)

        # Ignore 3 samples around transition zones (0, 20, 50, 80) for acoustic reverb resilience
        errors: list[tuple[float, AMSymbol]] = []
        for sym, tmpl in _AM_TEMPLATES.items():
            # Focus scoring on the discriminating interior window [15..88]
            err = float(np.mean(np.abs(norm[15:88] - tmpl[15:88])))
            errors.append((err, sym))
        errors.sort(key=lambda x: x[0])
        best_err, best_sym = errors[0]
        second_err = errors[1][0]
        conf = max(0.0, min(1.0, (second_err - best_err) / max(second_err, 1e-6)))
        return best_sym, conf

    def _classify_pm_second(self, sec_i: np.ndarray, sec_env: np.ndarray) -> tuple[int, float]:
        """Amplitude-weighted coherent BPSK bit integration over [0.16 s .. 0.96 s]."""
        w = sec_env[16:96]
        vals = sec_i[16:96]
        denom = float(np.sum(w)) + 1e-9
        soft = float(np.sum(vals * w) / denom)
        # Normalize soft score by carrier amplitude for stable soft correlation
        norm_soft = float(np.clip(soft / max(self._env_high, 1e-6), -2.0, 2.0))
        bit = 1 if norm_soft >= 0.0 else 0
        return bit, norm_soft

    def snapshot(self) -> DemodSnapshot:
        """Return a thread-safe snapshot for real-time GUI rendering."""
        with self._lock:
            n = 200
            env = list(self._bb_env)[-n:]
            irot = list(self._bb_i_rot)[-n:]
            flags = list(self._bb_tick_flags)[-n:]
            ticks = tuple(i for i, flg in enumerate(flags) if flg)
            sub_s = ((self._bb_index - self._tick_bin) % BASEBAND_RATE_HZ) / float(BASEBAND_RATE_HZ)
            freq_hz = self._costas_freq * BASEBAND_RATE_HZ / (2.0 * math.pi)
            return DemodSnapshot(
                listening=self._running,
                carrier_detected=self._carrier_detected,
                tick_locked=self._tick_locked,
                snr_db=self._snr_db,
                carrier_offset_hz=freq_hz,
                env_high=self._env_high,
                env_low=self._env_low,
                tick_bin=self._tick_bin,
                subsecond_s=sub_s,
                envelope_trace=tuple(env),
                bpsk_i_trace=tuple(irot),
                tick_marks=ticks,
                last_error=self._last_error,
            )
