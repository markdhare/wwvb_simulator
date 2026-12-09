"""Unified SCPI transport layer: Raw TCP Socket, PyVISA, RS-232 Serial, USBTMC, and Dry-Run."""

from __future__ import annotations

import socket
import struct
import threading
import time
from abc import ABC, abstractmethod
from typing import Callable


class SCPIInstrumentTransport(ABC):
    """Abstract transport for sending SCPI commands and queries."""

    def __init__(self, on_log: Callable[[str], None] | None = None) -> None:
        self._on_log = on_log
        self._lock = threading.Lock()
        self._connected = False

    @property
    def connected(self) -> bool:
        return self._connected

    def _log(self, msg: str) -> None:
        if self._on_log:
            self._on_log(msg)

    @abstractmethod
    def open(self) -> None:
        ...

    @abstractmethod
    def close(self) -> None:
        ...

    @abstractmethod
    def write(self, command: str) -> None:
        ...

    @abstractmethod
    def query(self, command: str) -> str:
        ...


class SocketTransport(SCPIInstrumentTransport):
    """Raw TCP/IP SCPI socket transport (default port 5025, zero VISA drivers required)."""

    def __init__(
        self,
        host: str,
        port: int = 5025,
        timeout_s: float = 3.0,
        terminator: str = "\n",
        on_log: Callable[[str], None] | None = None,
    ) -> None:
        super().__init__(on_log)
        self.host = host.strip()
        self.port = int(port)
        self.timeout_s = float(timeout_s)
        self.terminator = terminator
        self._sock: socket.socket | None = None

    def open(self) -> None:
        with self._lock:
            self._close_unlocked()
            sock = socket.create_connection((self.host, self.port), timeout=self.timeout_s)
            sock.settimeout(self.timeout_s)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self._sock = sock
            self._connected = True
            self._log(f"TCP connected {self.host}:{self.port}")

    def _close_unlocked(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            except Exception:  # noqa: BLE001
                pass
            self._sock = None
        self._connected = False

    def close(self) -> None:
        with self._lock:
            self._close_unlocked()

    def write(self, command: str) -> None:
        payload = (command.strip() + self.terminator).encode("ascii")
        with self._lock:
            if not self._sock:
                raise ConnectionError("TCP socket not connected")
            self._sock.sendall(payload)
        self._log(f"TX> {command.strip()}")

    def query(self, command: str) -> str:
        payload = (command.strip() + self.terminator).encode("ascii")
        with self._lock:
            if not self._sock:
                raise ConnectionError("TCP socket not connected")
            self._sock.sendall(payload)
            chunks: list[bytes] = []
            while True:
                data = self._sock.recv(4096)
                if not data:
                    break
                chunks.append(data)
                if b"\n" in data:
                    break
        resp = b"".join(chunks).decode("ascii", errors="replace").strip()
        self._log(f"TX> {command.strip()}  |  RX< {resp}")
        return resp


class VisaTransport(SCPIInstrumentTransport):
    """PyVISA transport supporting USB-TMC, LAN/VXI-11, GPIB, and ASRL."""

    def __init__(
        self,
        resource_name: str,
        backend: str = "",
        timeout_ms: int = 3000,
        on_log: Callable[[str], None] | None = None,
    ) -> None:
        super().__init__(on_log)
        self.resource_name = resource_name.strip()
        self.backend = backend
        self.timeout_ms = int(timeout_ms)
        self._rm = None
        self._inst = None

    def open(self) -> None:
        import pyvisa

        with self._lock:
            self._close_unlocked()
            try:
                rm = pyvisa.ResourceManager(self.backend) if self.backend else pyvisa.ResourceManager()
            except Exception:  # noqa: BLE001
                rm = pyvisa.ResourceManager("@py")
            inst = rm.open_resource(self.resource_name)
            inst.timeout = self.timeout_ms
            inst.write_termination = "\n"
            inst.read_termination = "\n"
            self._rm = rm
            self._inst = inst
            self._connected = True
            self._log(f"VISA opened {self.resource_name}")

    def _close_unlocked(self) -> None:
        if self._inst is not None:
            try:
                self._inst.close()
            except Exception:  # noqa: BLE001
                pass
            self._inst = None
        if self._rm is not None:
            try:
                self._rm.close()
            except Exception:  # noqa: BLE001
                pass
            self._rm = None
        self._connected = False

    def close(self) -> None:
        with self._lock:
            self._close_unlocked()

    def write(self, command: str) -> None:
        cmd = command.strip()
        with self._lock:
            if not self._inst:
                raise ConnectionError("VISA resource not open")
            self._inst.write(cmd)
        self._log(f"TX> {cmd}")

    def query(self, command: str) -> str:
        cmd = command.strip()
        with self._lock:
            if not self._inst:
                raise ConnectionError("VISA resource not open")
            resp = str(self._inst.query(cmd)).strip()
        self._log(f"TX> {cmd}  |  RX< {resp}")
        return resp


class SerialTransport(SCPIInstrumentTransport):
    """RS-232 serial transport (pyserial), tailored for HP 33120A (9600 8N2 DTR/DSR)."""

    def __init__(
        self,
        port: str,
        baudrate: int = 9600,
        stopbits: int = 2,
        dsrdtr: bool = True,
        timeout_s: float = 2.0,
        inter_cmd_delay_s: float = 0.02,
        on_log: Callable[[str], None] | None = None,
    ) -> None:
        super().__init__(on_log)
        self.port = port.strip()
        self.baudrate = int(baudrate)
        self.stopbits = int(stopbits)
        self.dsrdtr = bool(dsrdtr)
        self.timeout_s = float(timeout_s)
        self.inter_cmd_delay_s = float(inter_cmd_delay_s)
        self._ser = None

    def open(self) -> None:
        import serial

        with self._lock:
            self._close_unlocked()
            sb = serial.STOPBITS_TWO if self.stopbits == 2 else serial.STOPBITS_ONE
            self._ser = serial.Serial(
                port=self.port,
                baudrate=self.baudrate,
                bytesize=serial.EIGHTBITS,
                parity=serial.PARITY_NONE,
                stopbits=sb,
                timeout=self.timeout_s,
                write_timeout=self.timeout_s,
                dsrdtr=self.dsrdtr,
            )
            self._ser.reset_input_buffer()
            self._ser.reset_output_buffer()
            self._connected = True
            self._log(f"RS-232 opened {self.port} @ {self.baudrate} 8N{self.stopbits} DSR/DTR={self.dsrdtr}")

    def _close_unlocked(self) -> None:
        if self._ser is not None:
            try:
                self._ser.close()
            except Exception:  # noqa: BLE001
                pass
            self._ser = None
        self._connected = False

    def close(self) -> None:
        with self._lock:
            self._close_unlocked()

    def write(self, command: str) -> None:
        cmd = command.strip()
        with self._lock:
            if not self._ser:
                raise ConnectionError("Serial port not open")
            self._ser.write((cmd + "\r\n").encode("ascii"))
            self._ser.flush()
            if self.inter_cmd_delay_s > 0:
                time.sleep(self.inter_cmd_delay_s)
        self._log(f"TX> {cmd}")

    def query(self, command: str) -> str:
        cmd = command.strip()
        with self._lock:
            if not self._ser:
                raise ConnectionError("Serial port not open")
            self._ser.reset_input_buffer()
            self._ser.write((cmd + "\r\n").encode("ascii"))
            self._ser.flush()
            raw = self._ser.readline()
        resp = raw.decode("ascii", errors="replace").strip()
        self._log(f"TX> {cmd}  |  RX< {resp}")
        return resp


class USBTMCTransport(SCPIInstrumentTransport):
    """Direct PyUSB USBTMC bulk transport (e.g. Siglent VID 0xF4EC direct USB)."""

    SIGLENT_VID = 0xF4EC

    def __init__(
        self,
        vid: int = SIGLENT_VID,
        pid: int | None = None,
        timeout_ms: int = 3000,
        on_log: Callable[[str], None] | None = None,
    ) -> None:
        super().__init__(on_log)
        self.vid = int(vid)
        self.pid = int(pid) if pid is not None else None
        self.timeout_ms = int(timeout_ms)
        self._dev = None
        self._ep_out = None
        self._ep_in = None
        self._btag = 0

    def open(self) -> None:
        import usb.core
        import usb.util

        with self._lock:
            self._close_unlocked()
            kwargs = {"idVendor": self.vid}
            if self.pid is not None:
                kwargs["idProduct"] = self.pid
            dev = usb.core.find(**kwargs)
            if dev is None:
                pid_str = f"0x{self.pid:04X}" if self.pid is not None else "ANY"
                raise ConnectionError(
                    f"No USB device found for VID=0x{self.vid:04X}, PID={pid_str}. "
                    "Note: SAG1021I typically requires a host Siglent oscilloscope or WinUSB/libusb driver."
                )

            try:
                if dev.is_kernel_driver_active(0):
                    dev.detach_kernel_driver(0)
            except Exception:  # noqa: BLE001
                pass

            dev.set_configuration()
            cfg = dev.get_active_configuration()
            intf = cfg[(0, 0)]
            ep_out = usb.util.find_descriptor(
                intf,
                custom_match=lambda e: usb.util.endpoint_direction(e.bEndpointAddress)
                == usb.util.ENDPOINT_OUT,
            )
            ep_in = usb.util.find_descriptor(
                intf,
                custom_match=lambda e: usb.util.endpoint_direction(e.bEndpointAddress)
                == usb.util.ENDPOINT_IN,
            )
            if ep_out is None or ep_in is None:
                raise ConnectionError("USB device lacks bulk IN/OUT endpoints for USBTMC")

            self._dev = dev
            self._ep_out = ep_out
            self._ep_in = ep_in
            self._connected = True
            self._log(
                f"Direct USBTMC opened VID=0x{dev.idVendor:04X} PID=0x{dev.idProduct:04X}"
            )

    def _close_unlocked(self) -> None:
        if self._dev is not None:
            try:
                import usb.util

                usb.util.dispose_resources(self._dev)
            except Exception:  # noqa: BLE001
                pass
            self._dev = None
            self._ep_out = None
            self._ep_in = None
        self._connected = False

    def close(self) -> None:
        with self._lock:
            self._close_unlocked()

    def _next_btag(self) -> int:
        self._btag = (self._btag % 255) + 1
        return self._btag

    def _pack_dev_dep_msg_out(self, data: bytes) -> bytes:
        btag = self._next_btag()
        size = len(data)
        pad_len = (4 - (size % 4)) % 4
        # MsgID=1 (DEV_DEP_MSG_OUT), bTag, ~bTag, 0, TransferSize(LE32), bmTransferAttributes=1 (EOM), 3x0
        header = struct.pack("<BBBBI B3x", 1, btag, (~btag) & 0xFF, 0, size, 1)
        return header + data + (b"\x00" * pad_len)

    def _pack_request_dev_dep_msg_in(self, max_bytes: int = 4096) -> bytes:
        btag = self._next_btag()
        # MsgID=2 (REQUEST_DEV_DEP_MSG_IN)
        return struct.pack("<BBBBIB3x", 2, btag, (~btag) & 0xFF, 0, max_bytes, 0)

    def write(self, command: str) -> None:
        cmd = command.strip()
        pkt = self._pack_dev_dep_msg_out((cmd + "\n").encode("ascii"))
        with self._lock:
            if not self._ep_out:
                raise ConnectionError("Direct USBTMC not connected")
            self._ep_out.write(pkt, timeout=self.timeout_ms)
        self._log(f"TX> {cmd}")

    def query(self, command: str) -> str:
        cmd = command.strip()
        out_pkt = self._pack_dev_dep_msg_out((cmd + "\n").encode("ascii"))
        in_req = self._pack_request_dev_dep_msg_in(4096)
        with self._lock:
            if not self._ep_out or not self._ep_in:
                raise ConnectionError("Direct USBTMC not connected")
            self._ep_out.write(out_pkt, timeout=self.timeout_ms)
            self._ep_out.write(in_req, timeout=self.timeout_ms)
            raw = bytes(self._ep_in.read(4096, timeout=self.timeout_ms))
        if len(raw) >= 12:
            transfer_size = struct.unpack("<I", raw[4:8])[0]
            payload = raw[12 : 12 + transfer_size]
        else:
            payload = raw
        resp = payload.decode("ascii", errors="replace").strip()
        self._log(f"TX> {cmd}  |  RX< {resp}")
        return resp


class DryRunTransport(SCPIInstrumentTransport):
    """Virtual SCPI transport for bench testing & command inspection without hardware."""

    def __init__(
        self,
        fake_idn: str = "SIMULATED,DRY-RUN,000000,1.0",
        fake_opt: str = "001",
        on_log: Callable[[str], None] | None = None,
    ) -> None:
        super().__init__(on_log)
        self.fake_idn = fake_idn
        self.fake_opt = fake_opt
        self.history: list[str] = []

    def open(self) -> None:
        self._connected = True
        self._log(f"DRY-RUN connected ({self.fake_idn})")

    def close(self) -> None:
        self._connected = False
        self._log("DRY-RUN closed")

    def write(self, command: str) -> None:
        cmd = command.strip()
        self.history.append(cmd)
        self._log(f"[DRY] TX> {cmd}")

    def query(self, command: str) -> str:
        cmd = command.strip()
        self.history.append(cmd)
        if cmd.upper() == "*IDN?":
            resp = self.fake_idn
        elif cmd.upper() == "*OPT?":
            resp = self.fake_opt
        else:
            resp = "OK"
        self._log(f"[DRY] TX> {cmd}  |  RX< {resp}")
        return resp
