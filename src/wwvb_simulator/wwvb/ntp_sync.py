"""RFC 5905 SNTP client and monotonic-disciplined wall clock.

Provides sub-millisecond offset estimation against NIST / NTP pool servers
and exposes a smooth, monotonic-backed UTC clock immune to OS wall-clock jumps.
"""

from __future__ import annotations

import math
import socket
import struct
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable

NTP_EPOCH_DELTA = 2208988800  # Seconds between 1900-01-01 and 1970-01-01
DEFAULT_NTP_SERVERS = (
    "time.nist.gov",
    "pool.ntp.org",
    "time.google.com",
    "time.cloudflare.com",
)


@dataclass(frozen=True)
class NTPStatus:
    """Snapshot of the latest SNTP synchronization result."""

    synchronized: bool = False
    server: str = ""
    server_ip: str = ""
    offset_s: float = 0.0
    rtt_s: float = 0.0
    stratum: int = 0
    ref_id: str = ""
    last_sync_mono: float = 0.0
    last_sync_utc: datetime | None = None
    error: str = ""
    samples: int = 0

    @property
    def offset_ms(self) -> float:
        return self.offset_s * 1000.0

    @property
    def rtt_ms(self) -> float:
        return self.rtt_s * 1000.0

    @property
    def age_s(self) -> float:
        if not self.synchronized or self.last_sync_mono <= 0.0:
            return math.inf
        return max(0.0, time.monotonic() - self.last_sync_mono)


def _decode_ntp_timestamp(secs: int, frac: int) -> float:
    """Convert 64-bit NTP timestamp (seconds since 1900, 32-bit frac) to UNIX epoch float."""
    return (secs - NTP_EPOCH_DELTA) + (frac / 4294967296.0)


def _encode_ntp_timestamp(unix_ts: float) -> tuple[int, int]:
    """Convert UNIX timestamp float to 64-bit NTP (seconds, 32-bit fraction)."""
    ntp_ts = unix_ts + NTP_EPOCH_DELTA
    secs = int(ntp_ts)
    frac = int((ntp_ts - secs) * 4294967296.0) & 0xFFFFFFFF
    return secs, frac


def _decode_ref_id(stratum: int, raw: bytes) -> str:
    if stratum <= 1:
        return raw.rstrip(b"\x00").decode("ascii", errors="replace")
    return ".".join(str(b) for b in raw)


def parse_sntp_response(packet: bytes, t1_unix: float, t4_unix: float) -> tuple[float, float, int, str]:
    """Parse a 48-byte SNTP v4 server response packet.

    Returns (offset_s, rtt_s, stratum, ref_id).
    Offset theta = ((t2 - t1) + (t3 - t4)) / 2  (true_time = local_time + offset).
    Round-trip delay delta = (t4 - t1) - (t3 - t2).
    """
    if len(packet) < 48:
        raise ValueError(f"SNTP packet too short: {len(packet)} bytes")

    li_vn_mode, stratum, _poll, _prec, _root_d, _root_disp, ref_id_raw = struct.unpack(
        "!BBBBII4s", packet[:16]
    )
    mode = li_vn_mode & 0x07
    if mode not in (4, 5):
        raise ValueError(f"Unexpected NTP mode: {mode}")
    if stratum == 0:
        kod = ref_id_raw.decode("ascii", errors="replace")
        raise ValueError(f"NTP Kiss-o'-Death received: {kod}")

    # Receive timestamp T2 (bytes 32..40), Transmit timestamp T3 (bytes 40..48)
    t2_s, t2_f, t3_s, t3_f = struct.unpack("!IIII", packet[32:48])
    t2 = _decode_ntp_timestamp(t2_s, t2_f)
    t3 = _decode_ntp_timestamp(t3_s, t3_f)

    offset_s = ((t2 - t1_unix) + (t3 - t4_unix)) / 2.0
    rtt_s = max(0.0, (t4_unix - t1_unix) - (t3 - t2))
    ref_id = _decode_ref_id(stratum, ref_id_raw)
    return offset_s, rtt_s, stratum, ref_id


def query_sntp(
    server: str = "time.nist.gov",
    port: int = 123,
    timeout_s: float = 2.5,
    samples: int = 3,
) -> NTPStatus:
    """Query an NTP server with multiple samples and return the minimum-RTT estimate."""
    addr_info = socket.getaddrinfo(server, port, type=socket.SOCK_DGRAM)
    if not addr_info:
        raise OSError(f"Cannot resolve NTP server: {server}")

    family, socktype, proto, _canon, sockaddr = addr_info[0]
    server_ip = sockaddr[0]

    best: tuple[float, float, int, str] | None = None
    last_err: Exception | None = None
    valid_samples = 0

    with socket.socket(family, socktype, proto) as sock:
        sock.settimeout(timeout_s)
        for idx in range(max(1, samples)):
            try:
                t1_unix = time.time()
                t1_mono = time.monotonic()
                tx_s, tx_f = _encode_ntp_timestamp(t1_unix)
                # LI=0, VN=4, Mode=3 (client) => 0x23
                req = bytearray(48)
                req[0] = 0x23
                struct.pack_into("!II", req, 40, tx_s, tx_f)

                sock.sendto(req, sockaddr)
                resp, _ = sock.recvfrom(1024)
                t4_mono = time.monotonic()
                # Use monotonic delta from t1 to avoid local wall-clock jitter during RTT
                t4_unix = t1_unix + (t4_mono - t1_mono)

                offset_s, rtt_s, stratum, ref_id = parse_sntp_response(resp, t1_unix, t4_unix)
                valid_samples += 1
                if best is None or rtt_s < best[1]:
                    best = (offset_s, rtt_s, stratum, ref_id)
            except Exception as exc:  # noqa: BLE001
                last_err = exc
            if idx + 1 < samples:
                time.sleep(0.05)

    if best is None:
        raise RuntimeError(f"NTP sync failed for {server}: {last_err}")

    offset_s, rtt_s, stratum, ref_id = best
    now_mono = time.monotonic()
    synced_utc = datetime.fromtimestamp(time.time() + offset_s, tz=timezone.utc)
    return NTPStatus(
        synchronized=True,
        server=server,
        server_ip=server_ip,
        offset_s=offset_s,
        rtt_s=rtt_s,
        stratum=stratum,
        ref_id=ref_id,
        last_sync_mono=now_mono,
        last_sync_utc=synced_utc,
        error="",
        samples=valid_samples,
    )


class NTPDisciplinedClock:
    """Thread-safe UTC clock disciplined by periodic SNTP queries.

    Anchors calibrated UTC epoch time to `time.monotonic()` at sync time so
    short-term second boundaries remain rock-steady even if the OS clock steps.
    """

    def __init__(
        self,
        servers: tuple[str, ...] = DEFAULT_NTP_SERVERS,
        resync_interval_s: float = 300.0,
        on_status: Callable[[NTPStatus], None] | None = None,
    ) -> None:
        self._servers = list(servers)
        self._resync_interval_s = resync_interval_s
        self._on_status = on_status

        self._lock = threading.Lock()
        self._anchor_unix: float = time.time()
        self._anchor_mono: float = time.monotonic()
        self._status: NTPStatus = NTPStatus(synchronized=False)
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def status(self) -> NTPStatus:
        with self._lock:
            return self._status

    def now_timestamp(self) -> float:
        """Current NTP-disciplined UNIX timestamp (seconds, float)."""
        with self._lock:
            if self._status.synchronized:
                return self._anchor_unix + (time.monotonic() - self._anchor_mono)
            return time.time()

    def now_utc(self) -> datetime:
        """Current NTP-disciplined UTC datetime."""
        return datetime.fromtimestamp(self.now_timestamp(), tz=timezone.utc)

    def set_servers(self, servers: list[str]) -> None:
        cleaned = [s.strip() for s in servers if s.strip()]
        if cleaned:
            with self._lock:
                self._servers = cleaned

    def sync_now(self, server_override: str | None = None) -> NTPStatus:
        """Synchronize immediately (blocking) against the configured NTP servers."""
        with self._lock:
            targets = [server_override.strip()] if server_override and server_override.strip() else list(self._servers)

        errors: list[str] = []
        for host in targets:
            try:
                status = query_sntp(host)
                now_mono = time.monotonic()
                now_unix = time.time() + status.offset_s
                with self._lock:
                    self._anchor_mono = now_mono
                    self._anchor_unix = now_unix
                    self._status = status
                if self._on_status:
                    self._on_status(status)
                return status
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{host}: {exc}")

        err_msg = "; ".join(errors) if errors else "No NTP servers configured"
        with self._lock:
            prev = self._status
            failed = NTPStatus(
                synchronized=prev.synchronized,
                server=prev.server,
                server_ip=prev.server_ip,
                offset_s=prev.offset_s,
                rtt_s=prev.rtt_s,
                stratum=prev.stratum,
                ref_id=prev.ref_id,
                last_sync_mono=prev.last_sync_mono,
                last_sync_utc=prev.last_sync_utc,
                error=err_msg,
                samples=prev.samples,
            )
            self._status = failed
        if self._on_status:
            self._on_status(failed)
        return failed

    def sync_async(self, server_override: str | None = None) -> None:
        """Trigger a non-blocking one-shot sync in a daemon thread."""
        t = threading.Thread(
            target=self.sync_now,
            args=(server_override,),
            name="ntp-oneshot",
            daemon=True,
        )
        t.start()

    def start_background_sync(self) -> None:
        """Start periodic background NTP synchronization."""
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_loop, name="ntp-sync", daemon=True)
        self._thread.start()

    def stop_background_sync(self) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
            self._thread = None

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            self.sync_now()
            self._stop_event.wait(self._resync_interval_s)
