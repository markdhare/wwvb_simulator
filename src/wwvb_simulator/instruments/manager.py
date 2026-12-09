"""Instrument discovery, connection lifecycle, and precision live WWVB SCPI keyer."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Callable

from wwvb_simulator.instruments.base import (
    InstrumentConfig,
    InstrumentDriver,
    ModulationMode,
    TransportKind,
)
from wwvb_simulator.instruments.hp33120a import HP33120ADriver
from wwvb_simulator.instruments.sag1021i import SAG1021IDriver
from wwvb_simulator.instruments.sdg2042x import SDG2042XDriver
from wwvb_simulator.instruments.transport import (
    DryRunTransport,
    SCPIInstrumentTransport,
    SerialTransport,
    SocketTransport,
    USBTMCTransport,
    VisaTransport,
)
from wwvb_simulator.wwvb.encoder import PM_TRANSITION_OFFSET_S, WWVBFrame


@dataclass(frozen=True)
class InstrumentState:
    connected: bool = False
    transmitting: bool = False
    idn: str = ""
    warnings: tuple[str, ...] = ()
    error: str = ""
    tx_commands: int = 0


def discover_resources() -> dict[str, list[str]]:
    """Scan local VISA resources, serial COM/tty ports, and Siglent USB devices."""
    results: dict[str, list[str]] = {"visa": [], "serial": [], "usb_siglent": []}

    try:
        import pyvisa

        for backend in ("", "@py"):
            try:
                rm = pyvisa.ResourceManager(backend) if backend else pyvisa.ResourceManager()
                found = [str(r) for r in rm.list_resources()]
                rm.close()
                for item in found:
                    if item not in results["visa"]:
                        results["visa"].append(item)
                if found:
                    break
            except Exception:  # noqa: BLE001
                continue
    except Exception:  # noqa: BLE001
        pass

    try:
        import serial.tools.list_ports

        for p in serial.tools.list_ports.comports():
            desc = f"{p.device} ({p.description})" if p.description else p.device
            results["serial"].append(desc)
    except Exception:  # noqa: BLE001
        pass

    try:
        import usb.core

        devs = usb.core.find(find_all=True, idVendor=USBTMCTransport.SIGLENT_VID)
        if devs is not None:
            for d in devs:
                results["usb_siglent"].append(
                    f"VID=0x{d.idVendor:04X} PID=0x{d.idProduct:04X}"
                )
    except Exception:  # noqa: BLE001
        pass

    return results


def build_transport(
    config: InstrumentConfig,
    on_log: Callable[[str], None] | None = None,
) -> SCPIInstrumentTransport:
    """Factory creating the selected SCPI transport."""
    if config.transport == TransportKind.TCP_SOCKET:
        host = config.address.strip() or "127.0.0.1"
        return SocketTransport(host=host, port=config.port, on_log=on_log)

    if config.transport == TransportKind.PYVISA:
        return VisaTransport(resource_name=config.address.strip(), on_log=on_log)

    if config.transport == TransportKind.SERIAL_RS232:
        # Strip optional "(Description)" suffix if picked from scan dropdown
        port_name = config.address.strip().split(" ")[0]
        return SerialTransport(
            port=port_name,
            baudrate=config.baudrate,
            stopbits=2,
            dsrdtr=True,
            on_log=on_log,
        )

    if config.transport == TransportKind.DIRECT_USBTMC:
        pid: int | None = None
        addr = config.address.strip()
        if addr.lower().startswith("0x"):
            pid = int(addr, 16)
        elif addr.isdigit():
            pid = int(addr)
        return USBTMCTransport(vid=USBTMCTransport.SIGLENT_VID, pid=pid, on_log=on_log)

    # Dry-Run Simulator
    fake_map = {
        "hp33120a": ("HEWLETT-PACKARD,33120A,0,10.0-5.0-1.0", "001" if config.hp_force_opt001_phase else "0"),
        "sdg2042x": ("Siglent Technologies,SDG2042X,SDG2XCAD000001,2.01.01.35R3B2", ""),
        "sag1021i": ("Siglent Technologies,SDS2104X Plus,SDS2P000001,1.5.2R1", "AWG"),
    }
    fake_idn, fake_opt = fake_map.get(config.model, ("SIMULATED,GEN,0,1.0", ""))
    return DryRunTransport(fake_idn=fake_idn, fake_opt=fake_opt, on_log=on_log)


def build_driver(
    transport: SCPIInstrumentTransport,
    config: InstrumentConfig,
) -> InstrumentDriver:
    model = config.model.lower()
    if model == "hp33120a":
        return HP33120ADriver(transport, config)
    if model == "sag1021i":
        return SAG1021IDriver(transport, config)
    return SDG2042XDriver(transport, config)


class InstrumentManager:
    """Manages instrument connection and real-time sub-second SCPI keying."""

    def __init__(
        self,
        frame_and_time_provider: Callable[[], tuple[WWVBFrame, float, float]],
        on_log: Callable[[str], None] | None = None,
        on_state: Callable[[InstrumentState], None] | None = None,
    ) -> None:
        self._provider = frame_and_time_provider
        self._on_log = on_log
        self._on_state = on_state

        self._lock = threading.Lock()
        self._driver: InstrumentDriver | None = None
        self._state = InstrumentState()
        self._tx_stop = threading.Event()
        self._tx_thread: threading.Thread | None = None
        self._tx_count = 0

    @property
    def state(self) -> InstrumentState:
        with self._lock:
            return self._state

    def _emit_log(self, msg: str) -> None:
        self._tx_count += 1
        if self._on_log:
            self._on_log(msg)

    def _set_state(self, state: InstrumentState) -> None:
        with self._lock:
            self._state = state
        if self._on_state:
            self._on_state(state)

    def connect(self, config: InstrumentConfig) -> InstrumentState:
        self.disconnect()
        self._tx_count = 0
        try:
            transport = build_transport(config, on_log=self._emit_log)
            transport.open()
            driver = build_driver(transport, config)
            idn = driver.initialize()
            with self._lock:
                self._driver = driver
            st = InstrumentState(
                connected=True,
                transmitting=False,
                idn=idn,
                warnings=tuple(driver.warnings),
                error="",
                tx_commands=self._tx_count,
            )
            self._set_state(st)
            return st
        except Exception as exc:  # noqa: BLE001
            st = InstrumentState(
                connected=False,
                transmitting=False,
                idn="",
                warnings=(),
                error=str(exc),
                tx_commands=self._tx_count,
            )
            self._set_state(st)
            return st

    def disconnect(self) -> None:
        self.stop_keying()
        with self._lock:
            driver = self._driver
            self._driver = None
        if driver is not None:
            try:
                driver.shutdown()
            finally:
                try:
                    driver.transport.close()
                except Exception:  # noqa: BLE001
                    pass
        self._set_state(InstrumentState(connected=False, transmitting=False))

    def start_keying(self) -> tuple[bool, str]:
        with self._lock:
            driver = self._driver
        if driver is None:
            return False, "No instrument connected."
        if self._tx_thread is not None and self._tx_thread.is_alive():
            return True, "Already transmitting."

        self._tx_stop.clear()
        self._tx_thread = threading.Thread(
            target=self._keying_loop,
            args=(driver,),
            name="wwvb-scpi-keyer",
            daemon=True,
        )
        self._tx_thread.start()
        prev = self.state
        self._set_state(
            InstrumentState(
                connected=True,
                transmitting=True,
                idn=prev.idn,
                warnings=prev.warnings,
                error="",
                tx_commands=self._tx_count,
            )
        )
        return True, "RF keying active."

    def stop_keying(self) -> None:
        self._tx_stop.set()
        if self._tx_thread is not None:
            self._tx_thread.join(timeout=1.5)
            self._tx_thread = None
        with self._lock:
            driver = self._driver
            prev = self._state
        if driver is not None:
            try:
                driver.set_am_level(True)
            except Exception:  # noqa: BLE001
                pass
            self._set_state(
                InstrumentState(
                    connected=True,
                    transmitting=False,
                    idn=prev.idn,
                    warnings=prev.warnings,
                    error=prev.error,
                    tx_commands=self._tx_count,
                )
            )

    def _keying_loop(self, driver: InstrumentDriver) -> None:
        """High-precision sub-second SCPI state machine synced to the active clock."""
        comp_s = max(0.0, driver.config.latency_comp_ms / 1000.0)
        last_am_high: bool | None = None
        last_phase: float | None = None

        while not self._tx_stop.is_set():
            try:
                frame, sec_in_min, _epoch_s = self._provider()
                # Advance by SCPI latency compensation so RF transition lands on exact boundary
                eff_sec = (sec_in_min + comp_s) % 60.0
                sec_idx = int(eff_sec) % 60
                sub = eff_sec - int(eff_sec)

                _amp, am_is_low, phase_deg, _pm_bit = frame.signal_state(
                    sec_idx,
                    sub,
                    am_depth_db=driver.config.am_depth_db,
                )
                am_high = not am_is_low

                if am_high != last_am_high:
                    driver.set_am_level(am_high)
                    last_am_high = am_high

                if phase_deg != last_phase:
                    driver.set_phase_deg(phase_deg)
                    last_phase = phase_deg

                # Sleep until just before the next scheduled transition within this second
                bit = frame.bit_at(sec_idx)
                next_events = [1.0]
                if sub < PM_TRANSITION_OFFSET_S:
                    next_events.append(PM_TRANSITION_OFFSET_S)
                if sub < bit.am_drop_s:
                    next_events.append(bit.am_drop_s)
                next_t = min(next_events)
                wait_s = max(0.002, min(0.025, (next_t - sub) * 0.6))
                self._tx_stop.wait(wait_s)
            except Exception as exc:  # noqa: BLE001
                prev = self.state
                self._set_state(
                    InstrumentState(
                        connected=False,
                        transmitting=False,
                        idn=prev.idn,
                        warnings=prev.warnings,
                        error=f"Keying error: {exc}",
                        tx_commands=self._tx_count,
                    )
                )
                break
