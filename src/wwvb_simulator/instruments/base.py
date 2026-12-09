"""Base abstractions for WWVB SCPI signal generator drivers."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import Enum

from wwvb_simulator.instruments.transport import SCPIInstrumentTransport


class TransportKind(Enum):
    TCP_SOCKET = ("tcp", "TCP Socket (Port 5025)")
    PYVISA = ("visa", "PyVISA (USB-TMC / LAN / GPIB)")
    SERIAL_RS232 = ("serial", "RS-232 Serial (COM / ttyUSB)")
    DIRECT_USBTMC = ("usbtmc", "Direct USBTMC (PyUSB 0xF4EC)")
    DRY_RUN = ("dryrun", "Dry-Run SCPI Simulator")

    def __init__(self, key: str, label: str) -> None:
        self.key = key
        self.label = label


class ModulationMode(Enum):
    AM_ONLY = ("am", "AM Only (Legacy PWM)")
    AM_AND_PM = ("am_pm", "AM + BPSK Phase Shift")
    PM_ONLY = ("pm", "BPSK Phase Only (Constant Amp)")
    EXT_AM_BNC = ("ext_am", "Ext. AM Input (Rear BNC via Audio)")

    def __init__(self, key: str, label: str) -> None:
        self.key = key
        self.label = label


@dataclass(frozen=True)
class InstrumentCapabilities:
    model_name: str
    supports_am_keying: bool
    supports_pm_keying: bool
    supports_ext_am: bool
    default_transports: tuple[TransportKind, ...]
    notes: str


@dataclass
class InstrumentConfig:
    model: str = "sdg2042x"  # "hp33120a" | "sdg2042x" | "sag1021i"
    transport: TransportKind = TransportKind.TCP_SOCKET
    address: str = "192.168.1.50"  # IP, VISA resource, COM port, or PID hex
    port: int = 5025
    baudrate: int = 9600
    channel: int = 1
    load_ohms: str = "50"  # "50" or "HZ"
    carrier_hz: float = 60000.0
    high_vpp: float = 1.0
    am_depth_db: float = 17.0
    modulation_mode: ModulationMode = ModulationMode.AM_AND_PM
    latency_comp_ms: float = 15.0
    hp_force_opt001_phase: bool = False
    sag_dialect: str = "auto"  # "auto" | "sds2000x_hd" | "sds1000xe" | "direct_bswv"

    @property
    def low_vpp(self) -> float:
        return self.high_vpp * (10.0 ** (-abs(self.am_depth_db) / 20.0))


class InstrumentDriver(ABC):
    """Abstract SCPI driver for a 60 kHz WWVB signal generator."""

    def __init__(self, transport: SCPIInstrumentTransport, config: InstrumentConfig) -> None:
        self.transport = transport
        self.config = config
        self.idn: str = ""
        self.warnings: list[str] = []

    @property
    @abstractmethod
    def capabilities(self) -> InstrumentCapabilities:
        ...

    @abstractmethod
    def initialize(self) -> str:
        """Configure carrier, load, and initial modulation state. Returns IDN string."""
        ...

    @abstractmethod
    def set_am_level(self, high: bool) -> None:
        """Switch carrier between full power (high=True) and reduced power (high=False)."""
        ...

    @abstractmethod
    def set_phase_deg(self, phase_deg: float) -> None:
        """Set carrier phase in degrees (0.0 or 180.0 for WWVB BPSK)."""
        ...

    @abstractmethod
    def set_output_enabled(self, enabled: bool) -> None:
        ...

    @abstractmethod
    def shutdown(self) -> None:
        """Safely disable RF output and return instrument to local control if applicable."""
        ...
