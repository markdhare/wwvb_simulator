"""Compact industrial Audio Output Control Panel widget."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from wwvb_simulator.audio.engine import (
    AudioConfig,
    AudioMode,
    AudioOutputEngine,
    export_minute_wav,
    list_output_devices,
)
from wwvb_simulator.gui.theme import COLORS


class AudioControlPanel(QGroupBox):
    """Control bay for real-time WWVB audio synthesis and WAV export."""

    amDepthChanged = Signal(float)
    statusMessage = Signal(str)

    def __init__(
        self,
        engine: AudioOutputEngine,
        frame_getter,  # noqa: ANN001
        parent: QWidget | None = None,
    ) -> None:
        super().__init__("AUDIO OUTPUT // SYNTHESIZER", parent)
        self._engine = engine
        self._frame_getter = frame_getter
        self._build_ui()
        self._refresh_devices()
        self._on_mode_changed()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setSpacing(5)
        root.setContentsMargins(6, 8, 6, 6)

        grid = QGridLayout()
        grid.setHorizontalSpacing(6)
        grid.setVerticalSpacing(4)

        # Row 0: Mode
        grid.addWidget(QLabel("Mode:"), 0, 0)
        self.mode_combo = QComboBox()
        for m in AudioMode:
            self.mode_combo.addItem(m.label, m)
        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        grid.addWidget(self.mode_combo, 0, 1, 1, 3)

        # Row 1: Output Device
        grid.addWidget(QLabel("Device:"), 1, 0)
        self.device_combo = QComboBox()
        self.device_combo.setMinimumWidth(140)
        self.device_combo.currentIndexChanged.connect(self._apply_live_config)
        grid.addWidget(self.device_combo, 1, 1, 1, 2)
        self.refresh_dev_btn = QPushButton("↻")
        self.refresh_dev_btn.setFixedWidth(26)
        self.refresh_dev_btn.setToolTip("Rescan audio output devices")
        self.refresh_dev_btn.clicked.connect(self._refresh_devices)
        grid.addWidget(self.refresh_dev_btn, 1, 3)

        # Row 2: Sample Rate + Carrier Tone Hz
        grid.addWidget(QLabel("Rate:"), 2, 0)
        self.sr_combo = QComboBox()
        for sr in (48000, 96000, 192000, 44100):
            self.sr_combo.addItem(f"{sr} Hz", sr)
        self.sr_combo.currentIndexChanged.connect(self._apply_live_config)
        grid.addWidget(self.sr_combo, 2, 1)

        grid.addWidget(QLabel("Tone:"), 2, 2)
        self.tone_spin = QDoubleSpinBox()
        self.tone_spin.setRange(200.0, 20000.0)
        self.tone_spin.setSingleStep(100.0)
        self.tone_spin.setDecimals(0)
        self.tone_spin.setSuffix(" Hz")
        self.tone_spin.setValue(1000.0)
        self.tone_spin.valueChanged.connect(self._apply_live_config)
        grid.addWidget(self.tone_spin, 2, 3)

        # Row 3: AM Depth + Mod toggles
        grid.addWidget(QLabel("Depth:"), 3, 0)
        self.depth_combo = QComboBox()
        self.depth_combo.addItem("-17 dB (NIST)", 17.0)
        self.depth_combo.addItem("-14 dB", 14.0)
        self.depth_combo.addItem("-10 dB (Legacy)", 10.0)
        self.depth_combo.currentIndexChanged.connect(self._on_depth_changed)
        grid.addWidget(self.depth_combo, 3, 1)

        mod_row = QHBoxLayout()
        mod_row.setSpacing(8)
        self.am_check = QCheckBox("AM")
        self.am_check.setChecked(True)
        self.am_check.stateChanged.connect(self._apply_live_config)
        self.pm_check = QCheckBox("PM")
        self.pm_check.setChecked(True)
        self.pm_check.stateChanged.connect(self._apply_live_config)
        mod_row.addWidget(self.am_check)
        mod_row.addWidget(self.pm_check)
        grid.addLayout(mod_row, 3, 2, 1, 2)

        # Row 4: Gain slider
        grid.addWidget(QLabel("Level:"), 4, 0)
        gain_row = QHBoxLayout()
        self.gain_slider = QSlider(Qt.Orientation.Horizontal)
        self.gain_slider.setRange(0, 100)
        self.gain_slider.setValue(75)
        self.gain_slider.valueChanged.connect(self._on_gain_changed)
        self.gain_lbl = QLabel("75%")
        self.gain_lbl.setObjectName("MonoReadout")
        self.gain_lbl.setFixedWidth(34)
        gain_row.addWidget(self.gain_slider)
        gain_row.addWidget(self.gain_lbl)
        grid.addLayout(gain_row, 4, 1, 1, 3)

        root.addLayout(grid)

        # Engineering hint line
        self.hint_lbl = QLabel("")
        self.hint_lbl.setObjectName("SectionHint")
        self.hint_lbl.setWordWrap(True)
        root.addWidget(self.hint_lbl)

        # Action buttons
        btn_row = QHBoxLayout()
        btn_row.setSpacing(6)
        self.tx_btn = QPushButton("AUDIO TX: OFF")
        self.tx_btn.setObjectName("TxBtn")
        self.tx_btn.setCheckable(True)
        self.tx_btn.clicked.connect(self._toggle_audio)
        btn_row.addWidget(self.tx_btn, 2)

        self.wav_btn = QPushButton("EXPORT 60s WAV")
        self.wav_btn.setToolTip("Render the displayed 60-second WWVB minute frame to a stereo 16-bit WAV file")
        self.wav_btn.clicked.connect(self._export_wav)
        btn_row.addWidget(self.wav_btn, 1)
        root.addLayout(btn_row)

        self.status_lbl = QLabel("IDLE")
        self.status_lbl.setObjectName("MonoReadout")
        self.status_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")
        root.addWidget(self.status_lbl)
        root.addStretch(1)

    def _refresh_devices(self) -> None:
        self.device_combo.blockSignals(True)
        self.device_combo.clear()
        self.device_combo.addItem("System Default", None)
        for dev in list_output_devices():
            self.device_combo.addItem(f"[{dev.index}] {dev.name}", dev.index)
        self.device_combo.blockSignals(False)

    def _on_mode_changed(self) -> None:
        mode: AudioMode = self.mode_combo.currentData()
        is_audible = mode == AudioMode.AUDIBLE_MONITOR
        self.tone_spin.setEnabled(is_audible)

        # Suggest appropriate sample rate when switching modes
        idx = self.sr_combo.findData(mode.recommended_sr)
        if idx >= 0:
            self.sr_combo.blockSignals(True)
            self.sr_combo.setCurrentIndex(idx)
            self.sr_combo.blockSignals(False)

        hints = {
            AudioMode.AUDIBLE_MONITOR: "Audible sine carrier with -17 dB AM pulses & ±180° BPSK inversion.",
            AudioMode.SUBHARMONIC_20KHZ: "20 kHz square wave radiates 3rd harmonic at 60 kHz (PM shift = 60° -> 180° @ 60 kHz).",
            AudioMode.SUBHARMONIC_12KHZ: "12 kHz square wave radiates 5th harmonic at 60 kHz (PM shift = 36° -> 180° @ 60 kHz).",
            AudioMode.DIRECT_60KHZ: "Direct 60 kHz sine carrier — requires 192 kHz capable audio interface/DAC.",
            AudioMode.EXT_MOD_BASEBAND: "Stereo baseband: Left = AM envelope (-1/+1V), Right = PM key (for Ext AM/PSK BNC).",
        }
        self.hint_lbl.setText(hints.get(mode, ""))
        self._apply_live_config()

    def _on_depth_changed(self) -> None:
        depth = float(self.depth_combo.currentData())
        self.amDepthChanged.emit(depth)
        self._apply_live_config()

    def _on_gain_changed(self, val: int) -> None:
        self.gain_lbl.setText(f"{val}%")
        self._apply_live_config()

    def current_config(self) -> AudioConfig:
        return AudioConfig(
            mode=self.mode_combo.currentData(),
            carrier_hz=float(self.tone_spin.value()),
            sample_rate=int(self.sr_combo.currentData()),
            device_index=self.device_combo.currentData(),
            gain=self.gain_slider.value() / 100.0,
            am_depth_db=float(self.depth_combo.currentData()),
            enable_am=self.am_check.isChecked(),
            enable_pm=self.pm_check.isChecked(),
        )

    def _apply_live_config(self) -> None:
        self._engine.update_config(self.current_config())

    def _toggle_audio(self, checked: bool) -> None:
        if checked:
            ok, msg = self._engine.start(self.current_config())
            if ok:
                self.tx_btn.setText("AUDIO TX: LIVE")
                self.status_lbl.setText(msg)
                self.status_lbl.setStyleSheet(f"color: {COLORS['green']};")
                self.statusMessage.emit(msg)
            else:
                self.tx_btn.setChecked(False)
                self.tx_btn.setText("AUDIO TX: OFF")
                self.status_lbl.setText(msg)
                self.status_lbl.setStyleSheet(f"color: {COLORS['red']};")
                self.statusMessage.emit(msg)
        else:
            self._engine.stop()
            self.tx_btn.setText("AUDIO TX: OFF")
            self.status_lbl.setText("IDLE")
            self.status_lbl.setStyleSheet(f"color: {COLORS['text_muted']};")
            self.statusMessage.emit("Audio output stopped.")

    def _export_wav(self) -> None:
        frame = self._frame_getter()
        default_name = f"wwvb_{frame.utc_minute.strftime('%Y%m%d_%H%M')}Z.wav"
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Export 60-Second WWVB WAV",
            default_name,
            "WAV Audio (*.wav)",
        )
        if not path:
            return
        try:
            cfg = self.current_config()
            out = export_minute_wav(frame, path, cfg, duration_s=60.0)
            msg = f"Exported 60s WAV -> {out.name} ({cfg.sample_rate} Hz)"
            self.status_lbl.setText(msg)
            self.status_lbl.setStyleSheet(f"color: {COLORS['cyan']};")
            self.statusMessage.emit(msg)
        except Exception as exc:  # noqa: BLE001
            msg = f"WAV export failed: {exc}"
            self.status_lbl.setText(msg)
            self.status_lbl.setStyleSheet(f"color: {COLORS['red']};")
            self.statusMessage.emit(msg)
