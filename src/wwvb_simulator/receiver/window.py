"""Minimal industrial control-panel GUI for the companion WWVB Acoustic Receiver."""

from __future__ import annotations

import re
import time
from datetime import datetime, timezone

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QSizePolicy,
    QStatusBar,
    QVBoxLayout,
    QWidget,
)

from wwvb_simulator.gui.theme import COLORS, build_stylesheet, mono_font_family
from wwvb_simulator.gui.widgets.signal_indicators import PanelLED
from wwvb_simulator.receiver.clock_sync import (
    can_set_system_time,
    set_system_utc_time,
    set_system_utc_time_elevated,
)
from wwvb_simulator.receiver.decoder import DecodedWWVBTime, WWVBStreamDecoder
from wwvb_simulator.receiver.dsp import (
    DemodConfig,
    DemodMode,
    DemodSnapshot,
    DemodulatedSecond,
    WWVBAcousticDemodulator,
    list_input_devices,
)

FREQ_PRESETS = (
    ("1000 Hz (Audible)", 1000.0),
    ("600 Hz (Audible)", 600.0),
    ("1500 Hz (Audible)", 1500.0),
    ("2000 Hz (Audible)", 2000.0),
    ("16000 Hz (High Audio)", 16000.0),
    ("17500 Hz (Near-Ultrasonic)", 17500.0),
    ("18500 Hz (Near-Ultrasonic)", 18500.0),
    ("19000 Hz (Near-Ultrasonic)", 19000.0),
)


class ReceiverScopeWidget(QWidget):
    """Compact 2-second rolling AM envelope + Costas BPSK I-channel waveform monitor."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._snap: DemodSnapshot | None = None
        self.setMinimumSize(420, 112)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def set_snapshot(self, snap: DemodSnapshot) -> None:
        self._snap = snap
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802, ANN001
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w, h = self.width(), self.height()

        p.fillRect(self.rect(), QColor(COLORS["recessed_bg"]))
        p.setPen(QPen(QColor(COLORS["bezel_hi"]), 1))
        p.drawRect(QRectF(0.5, 0.5, w - 1, h - 1))

        plot = QRectF(36, 18, max(40.0, w - 44), max(40.0, h - 24))

        # Graticule
        p.setPen(QPen(QColor("#1F262E"), 1))
        for i in range(1, 8):
            gx = plot.left() + plot.width() * (i / 8.0)
            p.drawLine(gx, plot.top(), gx, plot.bottom())

        am_top = plot.top() + 3
        am_bot = plot.top() + plot.height() * 0.52
        pm_top = plot.top() + plot.height() * 0.60
        pm_bot = plot.bottom() - 3
        pm_mid = (pm_top + pm_bot) * 0.5

        p.setPen(QPen(QColor("#28313C"), 1, Qt.PenStyle.DashLine))
        p.drawLine(plot.left(), am_bot, plot.right(), am_bot)
        p.drawLine(plot.left(), pm_mid, plot.right(), pm_mid)

        f_small = QFont(mono_font_family(), 7)
        p.setFont(f_small)
        p.setPen(QColor(COLORS["amber"]))
        p.drawText(QRectF(2, am_top, 31, 12), Qt.AlignmentFlag.AlignRight, "ENV")
        p.setPen(QColor(COLORS["cyan"]))
        p.drawText(QRectF(2, pm_mid - 6, 31, 12), Qt.AlignmentFlag.AlignRight, "BPSK")

        snap = self._snap
        if snap is None or not snap.envelope_trace:
            p.setPen(QColor(COLORS["text_muted"]))
            p.drawText(plot, Qt.AlignmentFlag.AlignCenter, "MIC IDLE — CLICK LISTEN TO START")
            return

        # Header stats
        p.setFont(QFont(mono_font_family(), 7.5, QFont.Weight.Bold))
        p.setPen(QColor(COLORS["green"] if snap.carrier_detected else COLORS["text_muted"]))
        p.drawText(
            QRectF(6, 2, w - 12, 14),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            f"SNR: {snap.snr_db:+5.1f} dB   Δf: {snap.carrier_offset_hz:+5.2f} Hz",
        )
        p.setPen(QColor(COLORS["amber"] if snap.tick_locked else COLORS["text_muted"]))
        p.drawText(
            QRectF(6, 2, w - 12, 14),
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            "1 Hz LOCKED" if snap.tick_locked else "ACQUIRING 1 Hz TICK...",
        )

        env = snap.envelope_trace
        irot = snap.bpsk_i_trace
        n = len(env)
        if n < 2:
            return

        scale_env = max(max(env), snap.env_high * 1.15, 1e-5)

        # Locked 1 Hz vertical tick markers
        p.setPen(QPen(QColor("#FFFFFF"), 1.0, Qt.PenStyle.DotLine))
        for t_idx in snap.tick_marks:
            tx = plot.left() + plot.width() * (t_idx / float(n - 1))
            p.drawLine(QPointF(tx, plot.top()), QPointF(tx, plot.bottom()))

        # Adaptive high/low envelope reference lines
        y_hi = am_bot - (snap.env_high / scale_env) * (am_bot - am_top)
        y_lo = am_bot - (snap.env_low / scale_env) * (am_bot - am_top)
        y_mid = 0.5 * (y_hi + y_lo)
        p.setPen(QPen(QColor(COLORS["amber_dim"]), 1.0, Qt.PenStyle.DashLine))
        p.drawLine(QPointF(plot.left(), y_mid), QPointF(plot.right(), y_mid))

        # Envelope trace
        am_path = QPainterPath()
        for i, val in enumerate(env):
            x = plot.left() + plot.width() * (i / float(n - 1))
            y = am_bot - min(1.0, max(0.0, val / scale_env)) * (am_bot - am_top)
            if i == 0:
                am_path.moveTo(x, y)
            else:
                am_path.lineTo(x, y)
        p.setPen(QPen(QColor(COLORS["amber"]), 1.6))
        p.drawPath(am_path)

        # Costas BPSK I-channel trace
        pm_half = (pm_bot - pm_top) * 0.46
        scale_i = max(max(abs(v) for v in irot), snap.env_high * 1.1, 1e-5)
        pm_path = QPainterPath()
        for i, val in enumerate(irot):
            x = plot.left() + plot.width() * (i / float(n - 1))
            norm_v = max(-1.0, min(1.0, val / scale_i))
            y = pm_mid - norm_v * pm_half
            if i == 0:
                pm_path.moveTo(x, y)
            else:
                pm_path.lineTo(x, y)
        p.setPen(QPen(QColor(COLORS["cyan"]), 1.5))
        p.drawPath(pm_path)


class ReceiverBitRibbon(QWidget):
    """Compact 2x30 dual-layer (AM + PM) received bit progress ribbon."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._am: tuple[str, ...] = (".",) * 60
        self._pm: tuple[str, ...] = (".",) * 60
        self._cur_sec: int | None = None
        self.setMinimumSize(420, 74)
        self.setMaximumHeight(82)

    def set_bits(self, am: tuple[str, ...], pm: tuple[str, ...], current_sec: int | None) -> None:
        self._am = am if len(am) == 60 else (am + (".",) * 60)[:60]
        self._pm = pm if len(pm) == 60 else (pm + (".",) * 60)[:60]
        self._cur_sec = current_sec
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802, ANN001
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.fillRect(self.rect(), QColor(COLORS["recessed_bg"]))
        p.setPen(QPen(QColor(COLORS["bezel_border"]), 1))
        p.drawRect(QRectF(0.5, 0.5, self.width() - 1, self.height() - 1))

        pad_x = 30.0
        pad_y = 4.0
        cols = 30
        rows = 2
        cw = (self.width() - pad_x - 6.0) / cols
        rh = (self.height() - 2 * pad_y - 4.0) / rows

        mono = mono_font_family()
        f_lbl = QFont(mono, 6, QFont.Weight.Bold)
        f_bit = QFont(mono, 7, QFont.Weight.Bold)

        for row in range(rows):
            ry = pad_y + row * (rh + 4.0)
            p.setFont(f_lbl)
            p.setPen(QColor(COLORS["amber"]))
            p.drawText(QRectF(2, ry, 25, rh * 0.5), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, f"{row * 30:02d}A")
            p.setPen(QColor(COLORS["cyan"]))
            p.drawText(QRectF(2, ry + rh * 0.5, 25, rh * 0.5), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, f"{row * 30:02d}P")

            for col in range(cols):
                idx = row * 30 + col
                rx = pad_x + col * cw
                cell = QRectF(rx + 0.5, ry, cw - 1.0, rh)
                is_cur = idx == self._cur_sec

                bg = QColor("#292418") if is_cur else QColor("#161B21")
                p.setPen(QPen(QColor(COLORS["amber"] if is_cur else "#252C35"), 1.2 if is_cur else 0.7))
                p.setBrush(bg)
                p.drawRect(cell)

                am_c = self._am[idx]
                pm_c = self._pm[idx]

                p.setFont(f_bit)
                if am_c == "M":
                    p.setPen(QColor(COLORS["red"]))
                elif am_c == "1":
                    p.setPen(QColor(COLORS["amber"]))
                elif am_c == "0":
                    p.setPen(QColor("#8D99A8"))
                else:
                    p.setPen(QColor("#39424E"))
                p.drawText(QRectF(cell.left(), cell.top(), cell.width(), cell.height() * 0.5), Qt.AlignmentFlag.AlignCenter, am_c)

                if pm_c == "1":
                    p.setPen(QColor(COLORS["cyan"]))
                elif pm_c == "0":
                    p.setPen(QColor("#74879B"))
                else:
                    p.setPen(QColor("#39424E"))
                p.drawText(QRectF(cell.left(), cell.top() + cell.height() * 0.5, cell.width(), cell.height() * 0.5), Qt.AlignmentFlag.AlignCenter, pm_c)


class WWVBReceiverWindow(QMainWindow):
    """Compact industrial companion receiver for acoustic WWVB AM/BPSK demodulation."""

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("WWVB Receiver  //  Acoustic AM + BPSK Demodulator & Time Sync")
        self.resize(730, 620)
        self.setMinimumSize(660, 560)
        self.setStyleSheet(build_stylesheet())

        self._decoder = WWVBStreamDecoder(DemodMode.AM_AND_PM)
        self._demod = WWVBAcousticDemodulator(on_second=self._on_demod_second)
        self._last_tick_flash_mono: float = 0.0
        self._last_synced_frame_count: int = 0
        self._is_admin = can_set_system_time()

        self._build_ui()
        self._refresh_devices()

        self._timer = QTimer(self)
        self._timer.setInterval(40)  # 25 Hz smooth UI refresh
        self._timer.timeout.connect(self._tick_ui)
        self._timer.start()
        self._tick_ui()

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(7, 6, 7, 5)
        root.setSpacing(6)

        # 1. Top Header + 4 Status Bezel LEDs
        hdr = QFrame()
        hdr.setObjectName("HeaderChassis")
        hlay = QHBoxLayout(hdr)
        hlay.setContentsMargins(9, 5, 9, 5)
        hlay.setSpacing(8)

        title_col = QVBoxLayout()
        title_col.setSpacing(1)
        t_lbl = QLabel("WWVB RECEIVER")
        t_lbl.setObjectName("StationTitle")
        title_col.addWidget(t_lbl)
        s_lbl = QLabel("ACOUSTIC AM + BPSK DEMODULATOR")
        s_lbl.setObjectName("SectionHint")
        title_col.addWidget(s_lbl)
        hlay.addLayout(title_col)
        hlay.addStretch(1)

        self.led_carrier = PanelLED("CARRIER", on_color=COLORS["green"])
        self.led_tick = PanelLED("1Hz TICK", on_color=COLORS["amber"])
        self.led_am = PanelLED("AM LOCK", on_color=COLORS["amber"])
        self.led_pm = PanelLED("PM LOCK", on_color=COLORS["cyan"])
        for led in (self.led_carrier, self.led_tick, self.led_am, self.led_pm):
            hlay.addWidget(led)
        root.addWidget(hdr)

        # 2. VFD Decoded UTC Clock + Offset Telemetry
        vfd = QFrame()
        vfd.setObjectName("VfdDisplay")
        vlay = QVBoxLayout(vfd)
        vlay.setContentsMargins(10, 6, 10, 6)
        vlay.setSpacing(2)

        self.vfd_time_lbl = QLabel("---- -- --   --:--:--.- UTC")
        self.vfd_time_lbl.setObjectName("VfdTime")
        self.vfd_time_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        vlay.addWidget(self.vfd_time_lbl)

        self.vfd_meta_lbl = QLabel("PC CLOCK Δ: --- ms  |  DOY ---  |  DST: ---  |  DUT1: ---  |  FRAMES: 0")
        self.vfd_meta_lbl.setObjectName("VfdSub")
        self.vfd_meta_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        vlay.addWidget(self.vfd_meta_lbl)

        self.vfd_status_lbl = QLabel("IDLE — SELECT FREQUENCY & CLICK LISTEN")
        self.vfd_status_lbl.setObjectName("MonoReadout")
        self.vfd_status_lbl.setStyleSheet(f"color: {COLORS['text_secondary']};")
        self.vfd_status_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        vlay.addWidget(self.vfd_status_lbl)
        root.addWidget(vfd)

        # 3. Compact 60-Second Received Bit Ribbon (AM + PM)
        rib_grp = QGroupBox("RECEIVED 60-SECOND FRAME // TOP: AM (0/1/M)   BOTTOM: PM (0/1)")
        rlay = QVBoxLayout(rib_grp)
        rlay.setContentsMargins(5, 8, 5, 5)
        self.bit_ribbon = ReceiverBitRibbon()
        rlay.addWidget(self.bit_ribbon)
        root.addWidget(rib_grp)

        # 4. Real-Time Band-Limited Signal Scope
        scope_grp = QGroupBox("BAND-LIMITED DEMOD MONITOR // 2s ROLLING")
        slay = QVBoxLayout(scope_grp)
        slay.setContentsMargins(5, 8, 5, 5)
        self.scope = ReceiverScopeWidget()
        slay.addWidget(self.scope, 1)
        root.addWidget(scope_grp, 1)

        # 5. Minimal Control Deck (Mic, Frequency, BW, Mode, Listen, Set Clock)
        ctrl_grp = QGroupBox("RECEIVER TUNING // SYSTEM CLOCK SYNC")
        clay = QVBoxLayout(ctrl_grp)
        clay.setContentsMargins(7, 8, 7, 6)
        clay.setSpacing(6)

        grid = QGridLayout()
        grid.setHorizontalSpacing(6)
        grid.setVerticalSpacing(5)

        grid.addWidget(QLabel("Mic:"), 0, 0)
        self.mic_combo = QComboBox()
        self.mic_combo.currentIndexChanged.connect(self._apply_live_config)
        grid.addWidget(self.mic_combo, 0, 1, 1, 3)

        self.refresh_btn = QPushButton("↻")
        self.refresh_btn.setFixedWidth(28)
        self.refresh_btn.setToolTip("Rescan microphone / line-in devices")
        self.refresh_btn.clicked.connect(self._refresh_devices)
        grid.addWidget(self.refresh_btn, 0, 4)

        grid.addWidget(QLabel("Rate:"), 0, 5)
        self.sr_combo = QComboBox()
        for sr in (48000, 44100, 96000):
            self.sr_combo.addItem(f"{sr} Hz", sr)
        self.sr_combo.currentIndexChanged.connect(self._apply_live_config)
        grid.addWidget(self.sr_combo, 0, 6)

        grid.addWidget(QLabel("Freq:"), 1, 0)
        self.freq_combo = QComboBox()
        self.freq_combo.setEditable(True)
        for label, hz in FREQ_PRESETS:
            self.freq_combo.addItem(label, hz)
        self.freq_combo.currentIndexChanged.connect(self._apply_live_config)
        self.freq_combo.lineEdit().editingFinished.connect(self._apply_live_config)
        grid.addWidget(self.freq_combo, 1, 1, 1, 2)

        grid.addWidget(QLabel("BW:"), 1, 3)
        self.bw_combo = QComboBox()
        for bw in (40.0, 25.0, 60.0, 80.0):
            self.bw_combo.addItem(f"±{int(bw)} Hz", bw)
        self.bw_combo.currentIndexChanged.connect(self._apply_live_config)
        grid.addWidget(self.bw_combo, 1, 4)

        grid.addWidget(QLabel("Mode:"), 1, 5)
        self.mode_combo = QComboBox()
        for m in DemodMode:
            self.mode_combo.addItem(m.label, m)
        self.mode_combo.currentIndexChanged.connect(self._apply_live_config)
        grid.addWidget(self.mode_combo, 1, 6)

        clay.addLayout(grid)

        # Action button row
        act = QHBoxLayout()
        act.setSpacing(6)
        self.listen_btn = QPushButton("LISTEN: OFF")
        self.listen_btn.setObjectName("TxBtn")
        self.listen_btn.setCheckable(True)
        self.listen_btn.clicked.connect(self._toggle_listen)
        act.addWidget(self.listen_btn, 2)

        self.reset_btn = QPushButton("RESET LOCK")
        self.reset_btn.clicked.connect(self._reset_lock)
        act.addWidget(self.reset_btn, 1)

        self.sync_clock_btn = QPushButton("SET PC CLOCK")
        self.sync_clock_btn.setEnabled(False)
        self.sync_clock_btn.setToolTip("Set the Windows system UTC clock to the locked WWVB time (uses UAC if not elevated)")
        self.sync_clock_btn.clicked.connect(self._sync_system_clock_now)
        act.addWidget(self.sync_clock_btn, 2)

        self.auto_sync_chk = QCheckBox("Auto-Sync")
        self.auto_sync_chk.setToolTip(
            "Automatically update Windows system clock on each decoded minute (requires running elevated/with SeSystemtimePrivilege)"
        )
        act.addWidget(self.auto_sync_chk)
        clay.addLayout(act)

        root.addWidget(ctrl_grp)

        self.status_bar = QStatusBar()
        self.setStatusBar(self.status_bar)
        priv = "ELEVATED (Direct clock sync ready)" if self._is_admin else "STANDARD USER (Clock sync will request UAC)"
        self.status_bar.showMessage(f"READY — {priv}")

    def _refresh_devices(self) -> None:
        self.mic_combo.blockSignals(True)
        self.mic_combo.clear()
        self.mic_combo.addItem("System Default Mic", None)
        for dev in list_input_devices():
            self.mic_combo.addItem(f"[{dev.index}] {dev.name}", dev.index)
        self.mic_combo.blockSignals(False)

    def _parse_freq_hz(self) -> float:
        text = self.freq_combo.currentText().strip()
        m = re.search(r"(\d+(?:\.\d+)?)", text)
        if m:
            return max(200.0, min(45000.0, float(m.group(1))))
        data = self.freq_combo.currentData()
        return float(data) if data is not None else 1000.0

    def current_config(self) -> DemodConfig:
        return DemodConfig(
            carrier_hz=self._parse_freq_hz(),
            bandwidth_hz=float(self.bw_combo.currentData()),
            sample_rate=int(self.sr_combo.currentData()),
            device_index=self.mic_combo.currentData(),
            mode=self.mode_combo.currentData(),
        )

    def _apply_live_config(self) -> None:
        cfg = self.current_config()
        self._decoder.set_mode(cfg.mode)
        self._demod.update_config(cfg)

    def _toggle_listen(self, checked: bool) -> None:
        if checked:
            cfg = self.current_config()
            self._decoder.set_mode(cfg.mode)
            ok, msg = self._demod.start(cfg)
            if ok:
                self.listen_btn.setText("LISTEN: LIVE")
                self.status_bar.showMessage(msg)
            else:
                self.listen_btn.setChecked(False)
                self.listen_btn.setText("LISTEN: OFF")
                self.status_bar.showMessage(msg)
        else:
            self._demod.stop()
            self.listen_btn.setText("LISTEN: OFF")
            self.status_bar.showMessage("Microphone stopped.")

    def _reset_lock(self) -> None:
        self._decoder.reset()
        self._last_synced_frame_count = 0
        self._demod.update_config(self.current_config())
        self.status_bar.showMessage("Cleared frame alignment and time lock.")

    def _on_demod_second(self, sec: DemodulatedSecond) -> None:
        self._last_tick_flash_mono = time.monotonic()
        self._decoder.push_second(sec)

    def _sync_system_clock_now(self) -> None:
        dec = self._decoder.state
        now_utc = dec.current_utc_datetime()
        if now_utc is None:
            self.status_bar.showMessage("Cannot set clock: no WWVB time lock yet.")
            return
        res = set_system_utc_time_elevated(now_utc)
        self.status_bar.showMessage(res.message)

    def _tick_ui(self) -> None:
        snap = self._demod.snapshot()
        dec: DecodedWWVBTime = self._decoder.state

        # Update LEDs
        if snap.listening and snap.carrier_detected:
            self.led_carrier.set_state(True, f"{snap.snr_db:+.0f}dB", color=COLORS["green"], intensity=1.0)
        elif snap.listening:
            self.led_carrier.set_state(False, "NO SIG", color=COLORS["text_muted"], intensity=0.2)
        else:
            self.led_carrier.set_state(False, "IDLE", color=COLORS["text_muted"], intensity=0.1)

        tick_flash = (time.monotonic() - self._last_tick_flash_mono) < 0.22
        if snap.tick_locked:
            self.led_tick.set_state(True, "LOCK" if not tick_flash else "TICK!", color=COLORS["amber"], intensity=1.0 if tick_flash else 0.55)
        else:
            self.led_tick.set_state(False, "---", color=COLORS["amber"], intensity=0.1)

        self.led_am.set_state(dec.am_locked, "LOCK" if dec.am_locked else "---", color=COLORS["amber"], intensity=1.0 if dec.am_locked else 0.1)
        self.led_pm.set_state(dec.pm_locked, "LOCK" if dec.pm_locked else "---", color=COLORS["cyan"], intensity=1.0 if dec.pm_locked else 0.1)

        # Update VFD digital clock & metadata
        now_utc = dec.current_utc_datetime()
        if dec.locked and now_utc is not None:
            self.vfd_time_lbl.setText(
                f"{now_utc.strftime('%Y-%m-%d  %H:%M:%S')}.{now_utc.microsecond // 100000} UTC"
            )
            doy = now_utc.timetuple().tm_yday
            offset_ms = dec.pc_offset_s * 1000.0
            agree_s = "AM+PM OK" if dec.sources_agree else ("PM" if dec.pm_locked and not dec.am_locked else "AM")
            self.vfd_meta_lbl.setText(
                f"PC Δ: {offset_ms:+.1f} ms | DOY {doy:03d} | {dec.dst_status.name} | "
                f"DUT1: {dec.dut1_tenths / 10.0:+.1f}s | {agree_s} | RX:{dec.decoded_frames_count}"
            )
            self.vfd_status_lbl.setText(dec.status_text)
            self.sync_clock_btn.setEnabled(True)

            # Optional automatic clock sync on new decoded minute when running elevated
            if (
                self.auto_sync_chk.isChecked()
                and dec.decoded_frames_count > self._last_synced_frame_count
            ):
                self._last_synced_frame_count = dec.decoded_frames_count
                res = set_system_utc_time(now_utc)
                self.status_bar.showMessage(f"[AUTO-SYNC] {res.message}")
        else:
            self.vfd_time_lbl.setText("---- -- --   --:--:--.- UTC")
            self.vfd_meta_lbl.setText("PC CLOCK Δ: --- ms  |  DOY ---  |  DST: ---  |  DUT1: ---  |  FRAMES: 0")
            if not snap.listening:
                self.vfd_status_lbl.setText("IDLE — TUNE TO TRANSMITTER FREQUENCY & CLICK LISTEN")
            elif not snap.carrier_detected:
                self.vfd_status_lbl.setText(f"LISTENING @ {self._parse_freq_hz():.0f} Hz — WAITING FOR CARRIER...")
            elif not snap.tick_locked:
                self.vfd_status_lbl.setText("CARRIER DETECTED — LOCKING 1.000 s PULSE BOUNDARY...")
            else:
                self.vfd_status_lbl.setText(dec.status_text)
            self.sync_clock_btn.setEnabled(False)

        self.bit_ribbon.set_bits(dec.am_bits_current, dec.pm_bits_current, dec.current_second)
        self.scope.set_snapshot(snap)

    def closeEvent(self, event) -> None:  # noqa: N802, ANN001
        self._timer.stop()
        self._demod.stop()
        super().closeEvent(event)
