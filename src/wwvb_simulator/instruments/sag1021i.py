"""Siglent SAG1021I Isolated USB Arbitrary Waveform Generator Driver.

Supports BOTH deployment topologies:
1. Hosted via a Siglent Oscilloscope (Recommended):
   - Modern SCPI dialect (SDS2000X Plus / SDS800X HD / SDS1000X HD / SDS2000X HD):
       `:WGEN:FUNC SINE`, `:WGEN:FREQ 60000`, `:WGEN:AMPL <vpp>`, `:WGEN:PHAS <deg>`, `:WGEN:OUTP ON`
   - Classic Siglent Scope dialect (SDS1000X-E / SDS5000X):
       `C1:WGEN:BSWV WVTP,SINE,FRQ,60000,AMP,<vpp>,OFST,0,PHSE,<deg>`, `C1:WGEN:OUTP ON`
2. Direct Standalone USB (Experimental):
   - Direct USBTMC via PyUSB targeting Siglent VID `0xF4EC` using `C1:BSWV` / `C1:OUTP`.
   - Note: Officially Siglent ships the SAG1021I as an oscilloscope-hosted module; direct PC USB
     only works if the unit exposes a USBTMC/WinUSB endpoint with unlocked SCPI handling.
"""

from __future__ import annotations

from enum import Enum

from wwvb_simulator.instruments.base import (
    InstrumentCapabilities,
    InstrumentConfig,
    InstrumentDriver,
    ModulationMode,
    TransportKind,
)
from wwvb_simulator.instruments.transport import SCPIInstrumentTransport


class SAG1021IDialect(Enum):
    AUTO = ("auto", "Auto-detect from *IDN?")
    SDS2000X_HD = ("sds2000x_hd", "Hosted Scope (:WGEN:... — SDS2000X+/HD/800X HD)")
    SDS1000XE = ("sds1000xe", "Hosted Scope (C1:WGEN:BSWV — SDS1000X-E)")
    DIRECT_BSWV = ("direct_bswv", "Direct USB (C1:BSWV — Experimental Standalone)")

    def __init__(self, key: str, label: str) -> None:
        self.key = key
        self.label = label


class SAG1021IDriver(InstrumentDriver):
    """SCPI driver for Siglent SAG1021I (oscilloscope-hosted or direct USB experimental)."""

    def __init__(self, transport: SCPIInstrumentTransport, config: InstrumentConfig) -> None:
        super().__init__(transport, config)
        self._active_dialect: SAG1021IDialect = SAG1021IDialect.SDS2000X_HD
        self._last_high: bool | None = None
        self._last_phase: float | None = None

    @property
    def capabilities(self) -> InstrumentCapabilities:
        return InstrumentCapabilities(
            model_name="Siglent SAG1021I",
            supports_am_keying=True,
            supports_pm_keying=True,
            supports_ext_am=False,
            default_transports=(
                TransportKind.TCP_SOCKET,
                TransportKind.PYVISA,
                TransportKind.DIRECT_USBTMC,
                TransportKind.DRY_RUN,
            ),
            notes=(
                "Hosted via Siglent oscilloscope (:WGEN / C1:WGEN:BSWV over LAN 5025 or USB-TMC) "
                "or experimental Direct USBTMC (VID 0xF4EC). Supports AM + BPSK phase keying."
            ),
        )

    def _resolve_dialect(self, idn: str) -> SAG1021IDialect:
        req = self.config.sag_dialect.lower()
        if req == SAG1021IDialect.SDS2000X_HD.key:
            return SAG1021IDialect.SDS2000X_HD
        if req == SAG1021IDialect.SDS1000XE.key:
            return SAG1021IDialect.SDS1000XE
        if req == SAG1021IDialect.DIRECT_BSWV.key:
            return SAG1021IDialect.DIRECT_BSWV

        if self.config.transport == TransportKind.DIRECT_USBTMC:
            return SAG1021IDialect.DIRECT_BSWV

        upper = idn.upper()
        if "SDS1" in upper and "HD" not in upper:
            return SAG1021IDialect.SDS1000XE
        if "SAG" in upper or "SDG" in upper:
            return SAG1021IDialect.DIRECT_BSWV
        return SAG1021IDialect.SDS2000X_HD

    def initialize(self) -> str:
        self.warnings.clear()
        self._last_high = None
        self._last_phase = None

        self.idn = self.transport.query("*IDN?")
        self._active_dialect = self._resolve_dialect(self.idn)

        if self.config.transport == TransportKind.DIRECT_USBTMC:
            self.warnings.append(
                "SAG1021I Direct USB mode is experimental; Siglent officially routes SAG1021I "
                "through a host Siglent oscilloscope (:WGEN SCPI)."
            )

        if self.config.modulation_mode == ModulationMode.EXT_AM_BNC:
            self.warnings.append(
                "SAG1021I does not have a hardware External AM input; falling back to SCPI AM keying."
            )

        load_str = "HIZ" if self.config.load_ohms.upper() in ("HZ", "INF", "INFINITY") else "50"

        if self._active_dialect == SAG1021IDialect.SDS2000X_HD:
            self.transport.write(":WGEN:OUTP OFF")
            self.transport.write(f":WGEN:LOAD {load_str}")
            self.transport.write(":WGEN:FUNC SINE")
            self.transport.write(f":WGEN:FREQ {self.config.carrier_hz:.3f}")
            self.transport.write(f":WGEN:AMPL {self.config.high_vpp:.4f}")
            self.transport.write(":WGEN:OFFS 0")
            self.transport.write(":WGEN:PHAS 0")
            self.transport.write(":WGEN:OUTP ON")
        elif self._active_dialect == SAG1021IDialect.SDS1000XE:
            load_xe = "HZ" if load_str == "HIZ" else "50"
            self.transport.write("C1:WGEN:OUTP OFF")
            self.transport.write(f"C1:WGEN:OUTP LOAD,{load_xe}")
            self.transport.write(
                f"C1:WGEN:BSWV WVTP,SINE,FRQ,{self.config.carrier_hz:.3f},"
                f"AMP,{self.config.high_vpp:.4f},OFST,0,PHSE,0"
            )
            self.transport.write("C1:WGEN:OUTP ON")
        else:  # DIRECT_BSWV
            load_dir = "HZ" if load_str == "HIZ" else "50"
            self.transport.write("C1:OUTP OFF")
            self.transport.write(f"C1:OUTP LOAD,{load_dir}")
            self.transport.write(
                f"C1:BSWV WVTP,SINE,FRQ,{self.config.carrier_hz:.3f},"
                f"AMP,{self.config.high_vpp:.4f},OFST,0,PHSE,0"
            )
            self.transport.write("C1:OUTP ON")

        self._last_high = True
        self._last_phase = 0.0
        return self.idn

    def set_am_level(self, high: bool) -> None:
        if self.config.modulation_mode == ModulationMode.PM_ONLY:
            return
        if self._last_high is high:
            return
        vpp = self.config.high_vpp if high else self.config.low_vpp
        if self._active_dialect == SAG1021IDialect.SDS2000X_HD:
            self.transport.write(f":WGEN:AMPL {vpp:.4f}")
        elif self._active_dialect == SAG1021IDialect.SDS1000XE:
            self.transport.write(f"C1:WGEN:BSWV AMP,{vpp:.4f}")
        else:
            self.transport.write(f"C1:BSWV AMP,{vpp:.4f}")
        self._last_high = high

    def set_phase_deg(self, phase_deg: float) -> None:
        if self.config.modulation_mode not in (ModulationMode.AM_AND_PM, ModulationMode.PM_ONLY):
            return
        norm = 180.0 if (phase_deg % 360.0) >= 90.0 else 0.0
        if self._last_phase == norm:
            return
        if self._active_dialect == SAG1021IDialect.SDS2000X_HD:
            self.transport.write(f":WGEN:PHAS {norm:.1f}")
        elif self._active_dialect == SAG1021IDialect.SDS1000XE:
            self.transport.write(f"C1:WGEN:BSWV PHSE,{norm:.1f}")
        else:
            self.transport.write(f"C1:BSWV PHSE,{norm:.1f}")
        self._last_phase = norm

    def set_output_enabled(self, enabled: bool) -> None:
        state = "ON" if enabled else "OFF"
        if self._active_dialect == SAG1021IDialect.SDS2000X_HD:
            self.transport.write(f":WGEN:OUTP {state}")
        elif self._active_dialect == SAG1021IDialect.SDS1000XE:
            self.transport.write(f"C1:WGEN:OUTP {state}")
        else:
            self.transport.write(f"C1:OUTP {state}")

    def shutdown(self) -> None:
        try:
            self.set_output_enabled(False)
        except Exception:  # noqa: BLE001
            pass
