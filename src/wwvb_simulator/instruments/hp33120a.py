"""HP / Agilent 33120A Function/Arbitrary Waveform Generator driver.

Engineering notes for HP 33120A:
- RS-232 requires 9600 8N2 + DTR/DSR hardware handshaking and `SYST:REM` before SCPI commands.
- Mechanical output attenuator relays click across boundaries (~0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0 Vpp
  in 50-ohm load). Switching VOLT across a relay step produces ~10-20 ms switching glitches and relay wear!
  This driver warns when high_vpp / low_vpp straddle a relay threshold and also supports Rear-Panel
  External AM (`AM:SOUR EXT`) driven by the PC soundcard `Ext. Mod Baseband` output for click-free AM.
- Standard 33120A does NOT support CW phase-shift keying. Units with Option 001 (Phase-Lock / TCXO)
  support `PHAS:ADJ <deg>` which this driver auto-detects via `*OPT?` (or manual override).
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

# Approximate HP 33120A 50-ohm output attenuator relay transition thresholds (Vpp)
_HP33120A_RELAY_THRESHOLDS_50OHM = (0.05, 0.10, 0.25, 0.50, 1.00, 2.50, 5.00)


class HP33120ADriver(InstrumentDriver):
    """SCPI driver for the HP / Agilent 33120A."""

    def __init__(self, transport: SCPIInstrumentTransport, config: InstrumentConfig) -> None:
        super().__init__(transport, config)
        self.has_option_001: bool = False
        self._last_high: bool | None = None
        self._last_phase: float | None = None

    @property
    def capabilities(self) -> InstrumentCapabilities:
        return InstrumentCapabilities(
            model_name="HP / Agilent 33120A",
            supports_am_keying=True,
            supports_pm_keying=self.has_option_001 or self.config.hp_force_opt001_phase,
            supports_ext_am=True,
            default_transports=(
                TransportKind.SERIAL_RS232,
                TransportKind.PYVISA,
                TransportKind.DRY_RUN,
            ),
            notes=(
                "AM via SCPI VOLT keying or rear-panel EXT AM BNC (zero relay wear). "
                "BPSK phase shift requires Option 001 (PHAS:ADJ)."
            ),
        )

    def _check_relay_boundary(self) -> None:
        scale = 2.0 if self.config.load_ohms.upper() in ("HZ", "INF", "INFINITY") else 1.0
        hi = self.config.high_vpp
        lo = self.config.low_vpp
        crossed = [
            t * scale for t in _HP33120A_RELAY_THRESHOLDS_50OHM if lo < (t * scale) < hi
        ]
        if crossed and self.config.modulation_mode in (ModulationMode.AM_ONLY, ModulationMode.AM_AND_PM):
            vals = ", ".join(f"{v:.3g} Vpp" for v in crossed)
            self.warnings.append(
                f"HP 33120A attenuator relay threshold(s) ({vals}) lie between {lo:.3f} and {hi:.3f} Vpp. "
                "Expect relay clicking in SCPI VOLT keying; use 'Ext. AM Input (Rear BNC)' for click-free -17 dB AM."
            )

    def initialize(self) -> str:
        self.warnings.clear()
        self._last_high = None
        self._last_phase = None

        # Required for RS-232 remote control on 33120A; harmless on GPIB
        try:
            self.transport.write("SYST:REM")
        except Exception:  # noqa: BLE001
            pass

        self.idn = self.transport.query("*IDN?")
        try:
            opt = self.transport.query("*OPT?")
            self.has_option_001 = "001" in opt
        except Exception:  # noqa: BLE001
            self.has_option_001 = False

        self.transport.write("*CLS")
        load_cmd = "INF" if self.config.load_ohms.upper() in ("HZ", "INF", "INFINITY") else "50"
        self.transport.write(f"OUTP:LOAD {load_cmd}")
        self.transport.write("FUNC:SHAP SIN")
        self.transport.write(f"FREQ {self.config.carrier_hz:.3f}")
        self.transport.write("VOLT:UNIT VPP")
        self.transport.write("VOLT:OFFS 0")
        self.transport.write(f"VOLT {self.config.high_vpp:.4f}")

        if self.config.modulation_mode == ModulationMode.EXT_AM_BNC:
            # -17 dB attenuation corresponds to m = (1 - 0.1413)/(1 + 0.1413) ~ 75.2% (or ~86% for peak-referenced)
            low_ratio = 10.0 ** (-abs(self.config.am_depth_db) / 20.0)
            depth_pct = min(100.0, max(0.0, (1.0 - low_ratio) / (1.0 + low_ratio) * 100.0))
            self.transport.write("AM:SOUR EXT")
            self.transport.write(f"AM:DEPT {depth_pct:.1f}")
            self.transport.write("AM:STAT ON")
        else:
            self.transport.write("AM:STAT OFF")
            self._check_relay_boundary()

        if self.config.modulation_mode in (ModulationMode.AM_AND_PM, ModulationMode.PM_ONLY):
            if self.has_option_001 or self.config.hp_force_opt001_phase:
                self.transport.write("PHAS:ADJ 0")
                self._last_phase = 0.0
            else:
                self.warnings.append(
                    "HP 33120A Option 001 not detected via *OPT?; BPSK phase commands suppressed (AM active)."
                )

        return self.idn

    def set_am_level(self, high: bool) -> None:
        if self.config.modulation_mode in (ModulationMode.PM_ONLY, ModulationMode.EXT_AM_BNC):
            return
        if self._last_high is high:
            return
        vpp = self.config.high_vpp if high else self.config.low_vpp
        self.transport.write(f"VOLT {vpp:.4f}")
        self._last_high = high

    def set_phase_deg(self, phase_deg: float) -> None:
        if self.config.modulation_mode not in (ModulationMode.AM_AND_PM, ModulationMode.PM_ONLY):
            return
        if not (self.has_option_001 or self.config.hp_force_opt001_phase):
            return
        norm = 180.0 if (phase_deg % 360.0) >= 90.0 else 0.0
        if self._last_phase == norm:
            return
        self.transport.write(f"PHAS:ADJ {norm:.1f}")
        self._last_phase = norm

    def set_output_enabled(self, enabled: bool) -> None:
        # HP 33120A has no dedicated OUTP ON/OFF relay; simulate mute via minimum amplitude (50 mVpp)
        if not enabled:
            self.transport.write("AM:STAT OFF")
            self.transport.write("VOLT 0.05")
            self._last_high = None
        else:
            self.transport.write(f"VOLT {self.config.high_vpp:.4f}")
            self._last_high = True

    def shutdown(self) -> None:
        try:
            self.transport.write("AM:STAT OFF")
            self.transport.write("VOLT 0.05")
            self.transport.write("SYST:LOC")
        except Exception:  # noqa: BLE001
            pass
