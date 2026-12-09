"""Siglent SDG2042X (SDG2000X Series) Dual-Channel Function/AWG Driver.

Supports:
- Native simultaneous 60 kHz AM (-17 dB) + BPSK 180-deg phase keying via `C1:BSWV AMP,...` and `C1:BSWV PHSE,...`
- Raw TCP Socket (port 5025, zero VISA drivers), PyVISA (LAN/USB-TMC), or Direct USBTMC
- Rear-panel External AM (`C1:MDWV STATE,ON,AM,SRC,EXT,...`) option
"""

from __future__ import annotations

from wwvb_simulator.instruments.base import (
    InstrumentCapabilities,
    InstrumentConfig,
    InstrumentDriver,
    ModulationMode,
    TransportKind,
)
from wwvb_simulator.instruments.transport import SCPIInstrumentTransport


class SDG2042XDriver(InstrumentDriver):
    """SCPI driver for the Siglent SDG2042X / SDG2000X series."""

    def __init__(self, transport: SCPIInstrumentTransport, config: InstrumentConfig) -> None:
        super().__init__(transport, config)
        self._last_high: bool | None = None
        self._last_phase: float | None = None

    @property
    def _ch(self) -> str:
        return "C2" if self.config.channel == 2 else "C1"

    @property
    def capabilities(self) -> InstrumentCapabilities:
        return InstrumentCapabilities(
            model_name="Siglent SDG2042X",
            supports_am_keying=True,
            supports_pm_keying=True,
            supports_ext_am=True,
            default_transports=(
                TransportKind.TCP_SOCKET,
                TransportKind.PYVISA,
                TransportKind.DIRECT_USBTMC,
                TransportKind.DRY_RUN,
            ),
            notes="Full native 60 kHz AM + 180 deg BPSK phase keying via C1/C2:BSWV over TCP 5025 or USB-TMC.",
        )

    def initialize(self) -> str:
        self.warnings.clear()
        self._last_high = None
        self._last_phase = None

        self.idn = self.transport.query("*IDN?")
        ch = self._ch
        load_str = "HZ" if self.config.load_ohms.upper() in ("HZ", "INF", "INFINITY") else "50"

        self.transport.write(f"{ch}:OUTP OFF")
        self.transport.write(f"{ch}:OUTP LOAD,{load_str}")
        self.transport.write(
            f"{ch}:BSWV WVTP,SINE,FRQ,{self.config.carrier_hz:.3f},"
            f"AMP,{self.config.high_vpp:.4f},OFST,0,PHSE,0"
        )

        if self.config.modulation_mode == ModulationMode.EXT_AM_BNC:
            low_ratio = 10.0 ** (-abs(self.config.am_depth_db) / 20.0)
            depth_pct = min(100.0, max(0.0, (1.0 - low_ratio) / (1.0 + low_ratio) * 100.0))
            self.transport.write(
                f"{ch}:MDWV STATE,ON,AM,SRC,EXT,DEPTH,{depth_pct:.1f}"
            )
        else:
            self.transport.write(f"{ch}:MDWV STATE,OFF")

        self.transport.write(f"{ch}:OUTP ON")
        self._last_high = True
        self._last_phase = 0.0
        return self.idn

    def set_am_level(self, high: bool) -> None:
        if self.config.modulation_mode in (ModulationMode.PM_ONLY, ModulationMode.EXT_AM_BNC):
            return
        if self._last_high is high:
            return
        vpp = self.config.high_vpp if high else self.config.low_vpp
        self.transport.write(f"{self._ch}:BSWV AMP,{vpp:.4f}")
        self._last_high = high

    def set_phase_deg(self, phase_deg: float) -> None:
        if self.config.modulation_mode not in (ModulationMode.AM_AND_PM, ModulationMode.PM_ONLY):
            return
        norm = 180.0 if (phase_deg % 360.0) >= 90.0 else 0.0
        if self._last_phase == norm:
            return
        self.transport.write(f"{self._ch}:BSWV PHSE,{norm:.1f}")
        self._last_phase = norm

    def set_output_enabled(self, enabled: bool) -> None:
        state = "ON" if enabled else "OFF"
        self.transport.write(f"{self._ch}:OUTP {state}")

    def shutdown(self) -> None:
        try:
            self.transport.write(f"{self._ch}:MDWV STATE,OFF")
            self.transport.write(f"{self._ch}:OUTP OFF")
        except Exception:  # noqa: BLE001
            pass
