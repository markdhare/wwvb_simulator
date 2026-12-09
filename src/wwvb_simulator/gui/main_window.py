"""Main industrial control-panel window for the NIST WWVB Simulator."""

from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta, timezone

from PySide6.QtCore import QDateTime, QTimeZone, Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateTimeEdit,
    QDoubleSpinBox,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QSpinBox,
    QStatusBar,
    QVBoxLayout,
    QWidget,
)

from wwvb_simulator.audio.engine import AudioOutputEngine
from wwvb_simulator.gui.theme import COLORS, build_stylesheet
from wwvb_simulator.gui.widgets.audio_panel import AudioControlPanel
from wwvb_simulator.gui.widgets.bit_matrix import WWVBBitMatrix
from wwvb_simulator.gui.widgets.instrument_panel import InstrumentControlPanel
from wwvb_simulator.gui.widgets.signal_indicators import PanelLED, SubSecondPulseBar
from wwvb_simulator.gui.widgets.waveform_scope import WWVBScopeWidget
from wwvb_simulator.instruments.manager import InstrumentManager
from wwvb_simulator.wwvb.encoder import (
    DEFAULT_AM_DEPTH_DB,
    DSTStatus,
    LeapSecondWarning,
    WWVBFrame,
    encode_wwvb_frame,
)
from wwvb_simulator.wwvb.ntp_sync import DEFAULT_NTP_SERVERS, NTPDisciplinedClock, NTPStatus


class WWVBSimulatorWindow(QMainWindow):
    """Compact, information-dense industrial GUI for WWVB AM + PM time-code simulation."""

    _ntpStatusSignal = Signal(object)

    def __init__(self, start_ntp: bool = True) -> None:
        super().__init__()
        self.setWindowTitle("WWVB 60 kHz Time-Code Simulator  //  AM (SP 432) + Enhanced BPSK (Rev 1.13)")
        self.resize(1180, 760)
        self.setMinimumSize(980, 680)
        self.setStyleSheet(build_stylesheet())

        # Thread-safe shared simulation state read by audio & instrument threads
        self._state_lock = threading.Lock()
        self._live_mode: bool = True
        self._manual_running: bool = True
        self._manual_minute_utc: datetime = datetime.now(timezone.utc).replace(second=0, microsecond=0)
        self._manual_anchor_mono: float = time.monotonic()
        self._manual_sec_offset: float = 0.0
        self._am_depth_db: float = DEFAULT_AM_DEPTH_DB
        self._dut1_tenths: int = 0
        self._dst_override: DSTStatus | None = None
        self._leap_second: LeapSecondWarning = LeapSecondWarning.NONE
        self._allow_extended_pm: bool = True

        self._cached_minute_key: tuple | None = None
        self._cached_frame: WWVBFrame = encode_wwvb_frame(self._manual_minute_utc)
        self._inspected_second: int | None = None

        # Subsystems
        self._ntp_clock = NTPDisciplinedClock(
            servers=DEFAULT_NTP_SERVERS,
            resync_interval_s=300.0,
            on_status=lambda st: self._ntpStatusSignal.emit(st),
        )
        self._audio_engine = AudioOutputEngine(self._provide_frame_and_time)
        self._inst_manager = InstrumentManager(self._provide_frame_and_time)

        self._build_ui()

        # Wire instrument callbacks into panel (thread-safe via Qt signals)
        self._inst_manager._on_log = self.inst_panel.handle_log_from_thread
        self._inst_manager._on_state = self.inst_panel.handle_state_from_thread
        self._ntpStatusSignal.connect(self._on_ntp_status_ui)

        # ~30 Hz UI refresh timer for real-time blinking LEDs, sweep bar, and oscilloscope
        self._ui_timer = QTimer(self)
        self._ui_timer.setInterval(33)
        self._ui_timer.timeout.connect(self._tick_ui)
        self._ui_timer.start()

        self._tick_ui()
        if start_ntp:
            self._ntp_clock.start_background_sync()

    # ------------------------------------------------------------------
    # Thread-safe time & frame provider (shared by GUI, Audio, SCPI)
    # ------------------------------------------------------------------
    def _build_frame_for_minute(self, minute_utc: datetime) -> WWVBFrame:
        key = (
            minute_utc,
            self._dut1_tenths,
            self._dst_override,
            self._leap_second,
            self._allow_extended_pm,
        )
        if key != self._cached_minute_key:
            self._cached_frame = encode_wwvb_frame(
                minute_utc,
                dut1_tenths=self._dut1_tenths,
                dst_status=self._dst_override,
                leap_second=self._leap_second,
                allow_extended_pm=self._allow_extended_pm,
            )
            self._cached_minute_key = key
        return self._cached_frame

    def _provide_frame_and_time(self) -> tuple[WWVBFrame, float, float]:
        """Return (active_frame, sec_in_minute [0..60), epoch_seconds)."""
        with self._state_lock:
            live = self._live_mode
            if live:
                epoch_s = self._ntp_clock.now_timestamp()
                dt_utc = datetime.fromtimestamp(epoch_s, tz=timezone.utc)
                minute_utc = dt_utc.replace(second=0, microsecond=0)
                sec_in_min = dt_utc.second + dt_utc.microsecond / 1_000_000.0
                frame = self._build_frame_for_minute(minute_utc)
                return frame, sec_in_min, epoch_s

            # Manual / Arbitrary minute mode
            if self._manual_running:
                elapsed = time.monotonic() - self._manual_anchor_mono
                sec_in_min = (self._manual_sec_offset + elapsed) % 60.0
            else:
                sec_in_min = self._manual_sec_offset % 60.0
            minute_utc = self._manual_minute_utc
            frame = self._build_frame_for_minute(minute_utc)
            epoch_s = minute_utc.timestamp() + sec_in_min
            return frame, sec_in_min, epoch_s

    def _get_current_frame(self) -> WWVBFrame:
        frame, _, _ = self._provide_frame_and_time()
        return frame

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        main = QVBoxLayout(central)
        main.setContentsMargins(7, 6, 7, 5)
        main.setSpacing(6)

        # 1. Top Instrument Header + VFD Time Readout + Real-Time Annunciator LEDs
        main.addWidget(self._build_header_strip())

        # 2. Compact Time / Arbitrary Minute / Encoding Control Strip
        main.addWidget(self._build_time_control_strip())

        # 3. Center Primary Display: Dual-Layer 60-Second AM + PM Bit Matrix + Inspector
        main.addWidget(self._build_matrix_group(), 5)

        # 4. Lower Engineering Deck: Scope + Audio Synthesizer + SCPI Instrument Control
        lower = QHBoxLayout()
        lower.setSpacing(6)

        scope_group = QGroupBox("SIGNAL OSCILLOSCOPE // 1s FRAME")
        scope_lay = QVBoxLayout(scope_group)
        scope_lay.setContentsMargins(5, 8, 5, 5)
        scope_lay.setSpacing(4)
        self.scope_widget = WWVBScopeWidget()
        scope_lay.addWidget(self.scope_widget, 1)
        self.scope_legend = QLabel(
            "AM drop @0.0s (0=200, 1=500, M=800ms) | PM flips @+100ms"
        )
        self.scope_legend.setObjectName("SectionHint")
        scope_lay.addWidget(self.scope_legend)
        lower.addWidget(scope_group, 34)

        self.audio_panel = AudioControlPanel(self._audio_engine, self._get_current_frame)
        self.audio_panel.amDepthChanged.connect(self._on_am_depth_changed)
        self.audio_panel.statusMessage.connect(self._show_status)
        lower.addWidget(self.audio_panel, 30)

        self.inst_panel = InstrumentControlPanel(self._inst_manager)
        self.inst_panel.statusMessage.connect(self._show_status)
        lower.addWidget(self.inst_panel, 36)

        main.addLayout(lower, 4)

        # Status bar
        self.status_bar = QStatusBar()
        self.setStatusBar(self.status_bar)
        self.status_bar.showMessage("READY — Synchronizing UTC via SNTP (time.nist.gov)...")

    def _build_header_strip(self) -> QFrame:
        frame = QFrame()
        frame.setObjectName("HeaderChassis")
        lay = QHBoxLayout(frame)
        lay.setContentsMargins(8, 6, 8, 6)
        lay.setSpacing(10)

        # Left nameplate & mode selector
        left = QVBoxLayout()
        left.setSpacing(3)
        title = QLabel("WWVB // 60.000 kHz")
        title.setObjectName("StationTitle")
        left.addWidget(title)
        sub = QLabel("NIST SP 432 AM + REV 1.13 BPSK")
        sub.setObjectName("SectionHint")
        left.addWidget(sub)

        mode_row = QHBoxLayout()
        mode_row.setSpacing(4)
        self.live_btn = QPushButton("LIVE UTC")
        self.live_btn.setObjectName("ModeBtn")
        self.live_btn.setCheckable(True)
        self.live_btn.setChecked(True)
        self.live_btn.clicked.connect(lambda: self._set_live_mode(True))

        self.manual_btn = QPushButton("MANUAL MIN")
        self.manual_btn.setObjectName("ModeBtn")
        self.manual_btn.setCheckable(True)
        self.manual_btn.clicked.connect(lambda: self._set_live_mode(False))

        mode_row.addWidget(self.live_btn)
        mode_row.addWidget(self.manual_btn)
        left.addLayout(mode_row)
        lay.addLayout(left)

        # Center recessed VFD digital clock + frame telemetry
        vfd = QFrame()
        vfd.setObjectName("VfdDisplay")
        vfd_lay = QVBoxLayout(vfd)
        vfd_lay.setContentsMargins(10, 4, 10, 4)
        vfd_lay.setSpacing(1)

        self.vfd_time_lbl = QLabel("2026-01-01  00:00:00.0 UTC")
        self.vfd_time_lbl.setObjectName("VfdTime")
        self.vfd_time_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        vfd_lay.addWidget(self.vfd_time_lbl)

        self.vfd_meta_lbl = QLabel("DOY 001 | MIN-OF-CENTURY: 0 | PARITY: 00000 | DST: STD | PM: REGULAR")
        self.vfd_meta_lbl.setObjectName("VfdSub")
        self.vfd_meta_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        vfd_lay.addWidget(self.vfd_meta_lbl)

        self.pulse_bar = SubSecondPulseBar()
        vfd_lay.addWidget(self.pulse_bar)
        lay.addWidget(vfd, 1)

        # Right real-time blinking LED annunciator bank
        led_box = QHBoxLayout()
        led_box.setSpacing(4)
        self.led_am = PanelLED("AM RF", on_color=COLORS["amber"], off_color="#3A1515")
        self.led_am.setToolTip("Real-time WWVB carrier envelope: Bright Amber = 0 dB full power, Dim Red = -17 dB pulse drop")
        self.led_pm = PanelLED("PM BPSK", on_color=COLORS["cyan"], off_color="#1D2636")
        self.led_pm.setToolTip("Real-time carrier phase (transitions at +100 ms): Cyan = 180°, Slate/Blue = 0°")
        self.led_ntp = PanelLED("NTP LOCK", on_color=COLORS["green"], off_color="#2A2F37")
        self.led_ntp.setToolTip("SNTP clock synchronization lock status and offset")
        led_box.addWidget(self.led_am)
        led_box.addWidget(self.led_pm)
        led_box.addWidget(self.led_ntp)
        lay.addLayout(led_box)

        return frame

    def _build_time_control_strip(self) -> QFrame:
        bar = QFrame()
        bar.setObjectName("InspectorBar")
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(7, 4, 7, 4)
        lay.setSpacing(6)

        # Manual / arbitrary minute controls
        lay.addWidget(QLabel("UTC Min:"))
        self.dt_edit = QDateTimeEdit()
        self.dt_edit.setDisplayFormat("yyyy-MM-dd HH:mm")
        self.dt_edit.setTimeZone(QTimeZone.utc())
        self.dt_edit.setCalendarPopup(True)
        self.dt_edit.setDateTime(QDateTime.currentDateTimeUtc())
        self.dt_edit.setEnabled(False)
        self.dt_edit.dateTimeChanged.connect(self._on_manual_dt_changed)
        lay.addWidget(self.dt_edit)

        self.prev_min_btn = QPushButton("-1m")
        self.prev_min_btn.setFixedWidth(36)
        self.prev_min_btn.setEnabled(False)
        self.prev_min_btn.clicked.connect(lambda: self._step_manual_minute(-1))
        lay.addWidget(self.prev_min_btn)

        self.next_min_btn = QPushButton("+1m")
        self.next_min_btn.setFixedWidth(36)
        self.next_min_btn.setEnabled(False)
        self.next_min_btn.clicked.connect(lambda: self._step_manual_minute(1))
        lay.addWidget(self.next_min_btn)

        self.play_pause_btn = QPushButton("PAUSE")
        self.play_pause_btn.setCheckable(True)
        self.play_pause_btn.setEnabled(False)
        self.play_pause_btn.setFixedWidth(56)
        self.play_pause_btn.clicked.connect(self._toggle_manual_pause)
        lay.addWidget(self.play_pause_btn)

        self.manual_sec_spin = QSpinBox()
        self.manual_sec_spin.setRange(0, 59)
        self.manual_sec_spin.setPrefix("s:")
        self.manual_sec_spin.setFixedWidth(64)
        self.manual_sec_spin.setEnabled(False)
        self.manual_sec_spin.valueChanged.connect(self._on_manual_sec_changed)
        lay.addWidget(self.manual_sec_spin)

        # Divider
        div1 = QFrame()
        div1.setFrameShape(QFrame.Shape.VLine)
        div1.setStyleSheet(f"color: {COLORS['bezel_hi']};")
        lay.addWidget(div1)

        # Encoding parameter overrides (DUT1, DST, Leap Second, Extended PM)
        lay.addWidget(QLabel("DUT1:"))
        self.dut1_spin = QDoubleSpinBox()
        self.dut1_spin.setRange(-0.9, 0.9)
        self.dut1_spin.setSingleStep(0.1)
        self.dut1_spin.setDecimals(1)
        self.dut1_spin.setSuffix("s")
        self.dut1_spin.setFixedWidth(74)
        self.dut1_spin.valueChanged.connect(self._on_encoding_params_changed)
        lay.addWidget(self.dut1_spin)

        lay.addWidget(QLabel("DST:"))
        self.dst_combo = QComboBox()
        self.dst_combo.addItem("Auto (US)", None)
        for st in DSTStatus:
            self.dst_combo.addItem(st.name.replace("_", " ").title(), st)
        self.dst_combo.currentIndexChanged.connect(self._on_encoding_params_changed)
        lay.addWidget(self.dst_combo)

        lay.addWidget(QLabel("LS:"))
        self.ls_combo = QComboBox()
        for ls in LeapSecondWarning:
            self.ls_combo.addItem(ls.label, ls)
        self.ls_combo.currentIndexChanged.connect(self._on_encoding_params_changed)
        lay.addWidget(self.ls_combo)

        self.ext_pm_check = QCheckBox("6m Ext PM")
        self.ext_pm_check.setChecked(True)
        self.ext_pm_check.setToolTip("Enable NIST 6-minute Extended PM Tracking Mode on minutes :10-:15 and :40-:45")
        self.ext_pm_check.stateChanged.connect(self._on_encoding_params_changed)
        lay.addWidget(self.ext_pm_check)

        lay.addStretch(1)

        # NTP server selector & Sync softkey
        self.ntp_combo = QComboBox()
        self.ntp_combo.setEditable(True)
        for srv in DEFAULT_NTP_SERVERS:
            self.ntp_combo.addItem(srv)
        self.ntp_combo.setFixedWidth(135)
        lay.addWidget(self.ntp_combo)

        self.ntp_sync_btn = QPushButton("SYNC NTP")
        self.ntp_sync_btn.clicked.connect(self._trigger_ntp_sync)
        lay.addWidget(self.ntp_sync_btn)

        return bar

    def _build_matrix_group(self) -> QGroupBox:
        grp = QGroupBox("60-SECOND WWVB FRAME MATRIX // TOP: AM (PWM)   BOTTOM: ENHANCED PM (BPSK)")
        lay = QVBoxLayout(grp)
        lay.setContentsMargins(6, 9, 6, 6)
        lay.setSpacing(5)

        self.bit_matrix = WWVBBitMatrix()
        self.bit_matrix.bitHovered.connect(self._on_bit_hovered)
        self.bit_matrix.bitSelected.connect(self._on_bit_selected)
        lay.addWidget(self.bit_matrix, 1)

        # Compact Bit Inspector + Copy Vector bar
        insp = QFrame()
        insp.setObjectName("InspectorBar")
        ilay = QHBoxLayout(insp)
        ilay.setContentsMargins(8, 4, 8, 4)
        ilay.setSpacing(8)

        self.inspector_lbl = QLabel("Hover or click any second cell (00–59) to inspect AM/PM bit encoding.")
        self.inspector_lbl.setObjectName("MonoReadout")
        self.inspector_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        ilay.addWidget(self.inspector_lbl, 1)

        self.copy_vec_btn = QPushButton("COPY AM/PM")
        self.copy_vec_btn.setToolTip("Copy 60-second AM & PM bit strings and frame summary to clipboard")
        self.copy_vec_btn.clicked.connect(self._copy_frame_vectors)
        ilay.addWidget(self.copy_vec_btn)

        lay.addWidget(insp)
        return grp

    # ------------------------------------------------------------------
    # Event Handlers & Real-Time Tick
    # ------------------------------------------------------------------
    def _set_live_mode(self, live: bool) -> None:
        self.live_btn.setChecked(live)
        self.manual_btn.setChecked(not live)
        self.dt_edit.setEnabled(not live)
        self.prev_min_btn.setEnabled(not live)
        self.next_min_btn.setEnabled(not live)
        self.play_pause_btn.setEnabled(not live)
        self.manual_sec_spin.setEnabled(not live)

        with self._state_lock:
            if not live and self._live_mode:
                # Seed manual minute from current UTC minute
                now_utc = self._ntp_clock.now_utc().replace(second=0, microsecond=0)
                self._manual_minute_utc = now_utc
                self._manual_anchor_mono = time.monotonic()
                self._manual_sec_offset = 0.0
                self._manual_running = True
                self.dt_edit.blockSignals(True)
                self.dt_edit.setDateTime(
                    QDateTime.fromSecsSinceEpoch(int(now_utc.timestamp()), QTimeZone.utc())
                )
                self.dt_edit.blockSignals(False)
                self.play_pause_btn.setChecked(False)
                self.play_pause_btn.setText("PAUSE")
            self._live_mode = live
        self._show_status("LIVE UTC mode active (NTP disciplined)." if live else "MANUAL arbitrary-minute mode active.")

    def _on_manual_dt_changed(self, qdt: QDateTime) -> None:
        dt = datetime.fromtimestamp(qdt.toSecsSinceEpoch(), tz=timezone.utc).replace(second=0, microsecond=0)
        with self._state_lock:
            self._manual_minute_utc = dt
            self._cached_minute_key = None

    def _step_manual_minute(self, delta_min: int) -> None:
        with self._state_lock:
            self._manual_minute_utc = self._manual_minute_utc + timedelta(minutes=delta_min)
            dt = self._manual_minute_utc
            self._cached_minute_key = None
        self.dt_edit.blockSignals(True)
        self.dt_edit.setDateTime(QDateTime.fromSecsSinceEpoch(int(dt.timestamp()), QTimeZone.utc()))
        self.dt_edit.blockSignals(False)

    def _toggle_manual_pause(self, paused: bool) -> None:
        with self._state_lock:
            if paused:
                elapsed = time.monotonic() - self._manual_anchor_mono
                self._manual_sec_offset = (self._manual_sec_offset + elapsed) % 60.0
                self._manual_running = False
            else:
                self._manual_anchor_mono = time.monotonic()
                self._manual_running = True
        self.play_pause_btn.setText("RUN" if paused else "PAUSE")

    def _on_manual_sec_changed(self, sec: int) -> None:
        with self._state_lock:
            self._manual_sec_offset = float(sec)
            self._manual_anchor_mono = time.monotonic()

    def _on_encoding_params_changed(self) -> None:
        with self._state_lock:
            self._dut1_tenths = int(round(self.dut1_spin.value() * 10.0))
            self._dst_override = self.dst_combo.currentData()
            self._leap_second = self.ls_combo.currentData()
            self._allow_extended_pm = self.ext_pm_check.isChecked()
            self._cached_minute_key = None

    def _on_am_depth_changed(self, depth_db: float) -> None:
        with self._state_lock:
            self._am_depth_db = depth_db
        self.inst_panel.set_am_depth_db(depth_db)

    def _trigger_ntp_sync(self) -> None:
        server = self.ntp_combo.currentText().strip()
        self.led_ntp.set_state(True, "SYNC...", color=COLORS["amber"], intensity=0.8)
        self._show_status(f"Querying SNTP server {server or 'default'}...")
        self._ntp_clock.sync_async(server_override=server)

    def _on_ntp_status_ui(self, status: NTPStatus) -> None:
        if status.synchronized and not status.error:
            self.led_ntp.set_state(
                True,
                f"{status.offset_ms:+.1f}ms",
                color=COLORS["green"],
                intensity=1.0,
            )
            self._show_status(
                f"NTP LOCKED [{status.server} ({status.server_ip}) | S{status.stratum} {status.ref_id}] "
                f"offset={status.offset_ms:+.2f} ms, RTT={status.rtt_ms:.1f} ms"
            )
        elif status.synchronized:
            self.led_ntp.set_state(True, f"{status.offset_ms:+.1f}ms", color=COLORS["amber"], intensity=0.8)
            self._show_status(f"NTP resync warning: {status.error}")
        else:
            self.led_ntp.set_state(False, "UNSYNC", color=COLORS["red"], intensity=0.4)
            self._show_status(f"NTP sync failed (using local OS clock): {status.error}")

    def _on_bit_hovered(self, second: int) -> None:
        frame = self._get_current_frame()
        self._update_inspector_text(frame, second, prefix="HOVER")

    def _on_bit_selected(self, second: int) -> None:
        self._inspected_second = None if self._inspected_second == second else second
        frame = self._get_current_frame()
        if self._inspected_second is not None:
            self._update_inspector_text(frame, self._inspected_second, prefix="PINNED")
        else:
            self._update_inspector_text(frame, second, prefix="LIVE")

    def _update_inspector_text(self, frame: WWVBFrame, second: int, prefix: str = "LIVE") -> None:
        b = frame.bit_at(second)
        self.inspector_lbl.setText(
            f"[{prefix} :{b.second:02d}]  "
            f"AM={b.am_symbol.code} ({int(b.am_drop_s * 1000)}ms) {b.am_label}: {b.am_description}   ||   "
            f"PM={b.pm_bit} ({int(b.pm_phase_deg)}°) {b.pm_label}: {b.pm_description}"
        )

    def _copy_frame_vectors(self) -> None:
        frame = self._get_current_frame()
        text = (
            f"WWVB Frame UTC: {frame.utc_minute.strftime('%Y-%m-%d %H:%M UTC')} (DOY {frame.day_of_year:03d})\n"
            f"AM (60s): {frame.am_string}\n"
            f"PM (60s): {frame.pm_string}\n"
            f"time_min_26={frame.time_min_26} | time_par={''.join(map(str, frame.time_par_5))} | "
            f"dst_ls={''.join(map(str, frame.dst_ls_5))} | dst_next={''.join(map(str, frame.dst_next_6))} | "
            f"pm_extended={frame.pm_extended_mode}\n"
        )
        cb = QGuiApplication.clipboard()
        if cb is not None:
            cb.setText(text)
            self._show_status("Copied 60-second AM & PM frame vectors to clipboard.")

    def _show_status(self, msg: str) -> None:
        self.status_bar.showMessage(msg)

    def _tick_ui(self) -> None:
        frame, sec_in_min, _epoch_s = self._provide_frame_and_time()
        sec_idx = int(sec_in_min) % 60
        sub = sec_in_min - int(sec_in_min)

        amp_lin, am_is_low, phase_deg, active_pm = frame.signal_state(
            sec_idx,
            sub,
            am_depth_db=self._am_depth_db,
        )
        bit = frame.bit_at(sec_idx)
        prev_pm = frame.bit_at(sec_idx - 1).pm_bit if sec_idx > 0 else 0

        # Update VFD digital clock & telemetry
        mode_tag = "UTC" if self._live_mode else "SIM"
        self.vfd_time_lbl.setText(
            f"{frame.utc_minute.strftime('%Y-%m-%d  %H:%M')}:{sec_idx:02d}.{int(sub * 10)} {mode_tag}"
        )
        pm_mode_str = (
            f"EXT 6-MIN ({(frame.pm_extended_minute_index or 0) + 1}/6)"
            if frame.pm_extended_mode
            else "REG 1-MIN"
        )
        par_str = "".join(str(x) for x in reversed(frame.time_par_5))
        dst_ls_str = "".join(str(x) for x in frame.dst_ls_5)
        self.vfd_meta_lbl.setText(
            f"DOY {frame.day_of_year:03d} | MOC:{frame.time_min_26} | PAR:{par_str} | "
            f"DST_LS:{dst_ls_str} | LY:{int(frame.leap_year)} | PM:{pm_mode_str}"
        )

        # Update blinking real-time LEDs
        if am_is_low:
            self.led_am.set_state(
                True,
                f"-{int(self._am_depth_db)}dB",
                color=COLORS["red"],
                intensity=0.35,
            )
        else:
            self.led_am.set_state(True, "0 dB", color=COLORS["amber"], intensity=1.0)

        if active_pm:
            self.led_pm.set_state(True, "180°", color=COLORS["cyan"], intensity=1.0)
        else:
            self.led_pm.set_state(True, "0°", color=COLORS["blue"], intensity=0.45)

        self.pulse_bar.set_progress(sub, bit.am_drop_s, bit.am_symbol.code, bit.pm_bit, prev_pm)

        # Update 60-second dual-layer matrix
        self.bit_matrix.set_frame(frame)
        self.bit_matrix.set_playhead(sec_idx, sub)

        # Update oscilloscope (follows pinned second if user clicked a cell, else live second)
        disp_sec = self._inspected_second if self._inspected_second is not None else sec_idx
        self.scope_widget.set_state(
            frame=frame,
            second=disp_sec,
            subsecond_s=sub,
            am_depth_db=self._am_depth_db,
            live_cursor=(self._inspected_second is None),
        )

        if self._inspected_second is None:
            self._update_inspector_text(frame, sec_idx, prefix="LIVE")

        # Keep manual second spinbox synced while running
        if not self._live_mode and self._manual_running and not self.manual_sec_spin.hasFocus():
            self.manual_sec_spin.blockSignals(True)
            self.manual_sec_spin.setValue(sec_idx)
            self.manual_sec_spin.blockSignals(False)

    def closeEvent(self, event) -> None:  # noqa: N802, ANN001
        self._ui_timer.stop()
        self._audio_engine.stop()
        self._inst_manager.disconnect()
        self._ntp_clock.stop_background_sync()
        super().closeEvent(event)
