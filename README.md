# wwvb_simulator

Compact, cross-platform (Windows & Linux) industrial GUI for generating, visualizing, and transmitting **NIST WWVB 60 kHz** time codes — supporting both the legacy **Amplitude Modulation (SP 432 PWM)** layer and the **Enhanced Phase Modulation (Rev 1.13 BPSK)** layer, disciplined to **SNTP (RFC 5905)**.

## Features

- **Bit-Exact NIST WWVB Encoding**
  - **Legacy AM / PWM (NIST SP 432)**: Full 60-second BCD frame (minutes, hours, day-of-year, DUT1 sign & magnitude, 2-digit year, leap year, leap second warning, DST bits, position markers `FRM`, `P0`–`P5`). Supports `-17 dB` (modern), `-14 dB`, and `-10 dB` (legacy) carrier drops (`0.2 s` = `0`, `0.5 s` = `1`, `0.8 s` = `M`).
  - **Enhanced PM / BPSK (NIST Rev 1.13)**: Simultaneous 1 bps BPSK (`0°` / `180°` phase transition at `+0.100 s` inside the AM drop window), including the 13-bit `sync_T` word (`0011101101000`), Hamming(31, 26) parity `time_par[4:0]`, 26-bit minute-of-century counter `time[25:0]`, 5-bit `dst_ls`, 6-bit `dst_next`, and automatic **6-Minute Extended Tracking Mode** (`:10`–`:15` and `:40`–`:45` using NIST's 7-bit LFSR + 106-bit Fixed Timing Word).
- **Live UTC & Arbitrary-Minute Modes**
  - **Live Mode**: Monotonic-backed UTC clock disciplined via RFC 5905 SNTP (`time.nist.gov`, `pool.ntp.org`, `time.google.com`, `time.cloudflare.com`, or custom server) with stratum, RTT, and millisecond offset telemetry.
  - **Manual / Arbitrary Mode**: Select any UTC date & minute, override `DUT1`, `DST`, `Leap Second`, or `6m Ext PM`, step minute-by-minute, pause/scrub any second, or transmit the arbitrary minute continuously to test radio-controlled clocks across DST/leap boundaries.
- **Industrial Control-Panel GUI (PySide6 / Qt 6)**
  - Real-time blinking bezel LEDs (**AM RF** 0 dB / -17 dB, **PM BPSK** 0° / 180°, **NTP LOCK**) and 1.000 s pulse-width timing gauge.
  - Interactive 6×10 **Dual-Layer 60-Second Frame Matrix** showing both AM and PM bits, color-coded fields, live playhead sweep, hover/click engineering inspector, and one-click `COPY AM/PM`.
  - Real-time 2-channel **Signal Oscilloscope** visualizing the 1-second AM envelope and `+0.100 s` BPSK phase transition.
- **Live Audio Output & WAV Export**
  - **Audible Monitor**: Configurable sine tone (default `1000 Hz`) with AM drops and BPSK inversion.
  - **Sub-Harmonic Coil Drive**: `20 kHz` square wave (3rd harmonic = `60 kHz`, fundamental PM shift = `60°` → `180°` at `60 kHz`) and `12 kHz` square wave (5th harmonic = `60 kHz`, fundamental PM shift = `36°` → `180°` at `60 kHz`).
  - **Direct 60 kHz Carrier**: Pure `60 kHz` sine carrier for `192 kHz`-capable audio interfaces.
  - **Ext. Mod Baseband (Stereo)**: Left = AM envelope (`-1 / +1`), Right = PM key (`-1 / +1`) for driving rear-panel external modulation BNC inputs.
  - **Export 60s WAV**: Renders any minute frame to a 16-bit PCM stereo `.wav`.
- **SCPI Remote Instrument Control**
  - **Siglent SDG2042X**: Full native 60 kHz AM + 180° BPSK phase keying (`C1/C2:BSWV AMP/PHSE`), plus optional `MDWV EXT AM`, via Raw TCP Socket (`:5025`), PyVISA, or Direct USBTMC.
  - **HP / Agilent 33120A**: RS-232 (`9600 8N2` DTR/DSR + `SYST:REM` / `SYST:LOC`) or GPIB via PyVISA. Supports SCPI `VOLT` keying (with automatic attenuator relay-threshold wear warnings), Rear-Panel `AM:SOUR EXT` mode (click-free hardware AM), and auto-detected **Option 001** BPSK phase keying (`PHAS:ADJ 0/180`).
  - **Siglent SAG1021I**: Supports **oscilloscope-hosted** SCPI (`:WGEN:` for SDS2000X Plus / SDS800X HD / SDS1000X HD and `C1:WGEN:BSWV` for SDS1000X-E) over LAN `:5025` or PyVISA, plus **experimental Direct USBTMC** (`VID 0xF4EC` via PyUSB).
  - **Dry-Run SCPI Simulator**: Built-in virtual transport to inspect live SCPI commands without hardware attached.

## Pocket Web App (GitHub Pages: `docs/`)

A self-contained, zero-dependency mobile & desktop web transceiver lives in [`docs/`](docs/index.html) for deployment via **GitHub Pages** (`Settings → Pages → Build and deployment → Source: Deploy from a branch → main / docs`):

- **TX SEND**: Live UTC or Manual minute WWVB AM + BPSK audio transmission via Web Audio API (`AudioWorklet` with `ScriptProcessor` fallback), including audible tones (`600`–`2000 Hz`), near-ultrasonic (`17.5`–`19.0 kHz`), and sub-harmonic square waves (`20 kHz` 3rd / `12 kHz` 5th → `60 kHz`) for setting real atomic watches/clocks next to a phone speaker. Includes real-time 1 Hz PPS, AM RF, and PM BPSK blinking LEDs, pulse progress gauge, interactive 60-second bit grid, optional HTTPS time check, and Screen Wake Lock.
- **RX LISTEN**: Microphone capture with `echoCancellation`/`noiseSuppression`/`autoGainControl` disabled, running the same band-limited I/Q demodulator, 50 ms edge 1 Hz PPS lock, 2nd-order BPSK Costas loop, and dual AM + Hamming(31,26) PM decoder live in the browser. *(Note: Mobile browsers require HTTPS for microphone access, which GitHub Pages provides automatically.)*

## Companion App: Acoustic WWVB Receiver (`wwvb-receiver`)

Includes a minimal companion receiver GUI designed to run on a second PC nearby and lock onto the audible (e.g. `600`–`2000 Hz`) or near-ultrasonic (`17.5`–`19.0 kHz`) signal from `wwvb-simulator` over speakers and microphone:

- **Band-Limited I/Q Demodulator**: Quadrature downconversion at any user-selectable frequency (`±25` to `±80 Hz` complex 2-pole LPF), real-time SNR & carrier offset tracking, and a 1.000 s falling-edge correlator that locks onto exact top-of-second transitions.
- **Dual AM + BPSK Decoding**: Decodes legacy AM/PWM (`0`/`1`/`M`) and coherent Costas-loop BPSK simultaneously (automatically resolving 180° polarity via the 14-bit `sync_T` word and performing single-bit **Hamming(31, 26)** error correction).
- **Windows System Clock Sync**: Displays live PC clock offset (`Δ ms`) and can set the Windows system UTC clock via `kernel32.SetSystemTime` (directly if elevated, or via UAC prompt / optional Auto-Sync).

```bash
# Launch the companion acoustic receiver
uv run wwvb-receiver
# or
uv run python -m wwvb_simulator.receiver
```

## Quick Start

Requires Python 3.11+ and [`uv`](https://docs.astral.sh/uv/) (or standard `pip`).

```bash
# Install dependencies (Windows or Linux)
uv sync

# Launch the GUI
uv run wwvb-simulator
# or
uv run python -m wwvb_simulator
```

### Linux Notes
- Install PortAudio runtime for live audio if not already present (e.g. `sudo apt install libportaudio2`).
- For direct USB-TMC / RS-232 access without `sudo`, ensure your user is in `dialout` / `plugdev` with appropriate `udev` rules (e.g. `SUBSYSTEM=="usb", ATTR{idVendor}=="f4ec", MODE="0666"`).

### Windows Notes
- `PySide6-Essentials`, `sounddevice`, `pyvisa-py`, and `pyserial` work out of the box with no separate VISA runtime needed for TCP port `5025` or RS-232 COM ports.
- For Direct USBTMC (`pyusb`), assign WinUSB/libusb to the USB interface if not using NI-VISA.

## Running Tests

```bash
uv sync --extra dev
uv run pytest -v
```

The test suite cross-validates both AM and Enhanced PM (regular and 6-minute extended modes) bit-for-bit against the NIST reference implementation across leap years, DST transitions, DUT1 offsets, and leap seconds, plus SNTP parsing, FFT audio harmonic verification, SCPI driver command sequences, and offscreen GUI checks.
