"""Tests for HP 33120A, Siglent SDG2042X, and Siglent SAG1021I SCPI drivers."""

from __future__ import annotations

from datetime import datetime, timezone

from wwvb_simulator.instruments.base import InstrumentConfig, ModulationMode, TransportKind
from wwvb_simulator.instruments.hp33120a import HP33120ADriver
from wwvb_simulator.instruments.manager import InstrumentManager
from wwvb_simulator.instruments.sag1021i import SAG1021IDriver
from wwvb_simulator.instruments.sdg2042x import SDG2042XDriver
from wwvb_simulator.instruments.transport import DryRunTransport
from wwvb_simulator.wwvb.encoder import encode_wwvb_frame


def test_hp33120a_scpi_and_relay_warning() -> None:
    tr = DryRunTransport(fake_idn="HEWLETT-PACKARD,33120A,0,10.0", fake_opt="001")
    tr.open()
    cfg = InstrumentConfig(
        model="hp33120a",
        transport=TransportKind.DRY_RUN,
        high_vpp=1.2,  # Low ~0.169 Vpp crosses 0.25, 0.5, 1.0 Vpp relay boundaries
        am_depth_db=17.0,
        modulation_mode=ModulationMode.AM_AND_PM,
    )
    drv = HP33120ADriver(tr, cfg)
    idn = drv.initialize()
    assert "33120A" in idn
    assert drv.has_option_001 is True
    assert any("relay" in w.lower() for w in drv.warnings)
    assert "SYST:REM" in tr.history
    assert "FREQ 60000.000" in tr.history

    drv.set_am_level(False)
    drv.set_phase_deg(180.0)
    drv.set_am_level(True)
    drv.shutdown()

    assert any(cmd.startswith("VOLT 0.1695") for cmd in tr.history)
    assert "PHAS:ADJ 180.0" in tr.history
    assert "SYST:LOC" in tr.history


def test_sdg2042x_am_and_bpsk_scpi() -> None:
    tr = DryRunTransport(fake_idn="Siglent Technologies,SDG2042X,SDG2X0001,2.01")
    tr.open()
    cfg = InstrumentConfig(
        model="sdg2042x",
        channel=2,
        load_ohms="50",
        high_vpp=2.0,
        am_depth_db=17.0,
        modulation_mode=ModulationMode.AM_AND_PM,
    )
    drv = SDG2042XDriver(tr, cfg)
    drv.initialize()
    drv.set_am_level(False)
    drv.set_phase_deg(180.0)
    drv.set_am_level(True)
    drv.shutdown()

    assert "C2:OUTP LOAD,50" in tr.history
    assert any(cmd.startswith("C2:BSWV WVTP,SINE,FRQ,60000.000,AMP,2.0000") for cmd in tr.history)
    assert "C2:BSWV PHSE,180.0" in tr.history
    assert tr.history[-1] == "C2:OUTP OFF"


def test_sag1021i_all_dialects() -> None:
    # 1. Hosted SDS2000X Plus / HD (:WGEN:)
    tr1 = DryRunTransport(fake_idn="Siglent Technologies,SDS2104X Plus,SDS2P001,1.5")
    tr1.open()
    drv1 = SAG1021IDriver(tr1, InstrumentConfig(model="sag1021i", sag_dialect="auto"))
    drv1.initialize()
    drv1.set_am_level(False)
    drv1.set_phase_deg(180.0)
    drv1.shutdown()
    assert ":WGEN:FREQ 60000.000" in tr1.history
    assert ":WGEN:PHAS 180.0" in tr1.history
    assert ":WGEN:OUTP OFF" in tr1.history

    # 2. Hosted SDS1000X-E (C1:WGEN:BSWV)
    tr2 = DryRunTransport(fake_idn="Siglent Technologies,SDS1104X-E,SDS1E001,6.1")
    tr2.open()
    drv2 = SAG1021IDriver(tr2, InstrumentConfig(model="sag1021i", sag_dialect="auto"))
    drv2.initialize()
    drv2.set_phase_deg(180.0)
    assert any(cmd.startswith("C1:WGEN:BSWV WVTP,SINE,FRQ,60000.000") for cmd in tr2.history)
    assert "C1:WGEN:BSWV PHSE,180.0" in tr2.history

    # 3. Direct USB standalone experimental (C1:BSWV)
    tr3 = DryRunTransport(fake_idn="Siglent Technologies,SAG1021I,SAG001,1.0")
    tr3.open()
    drv3 = SAG1021IDriver(tr3, InstrumentConfig(model="sag1021i", sag_dialect="direct_bswv"))
    drv3.initialize()
    drv3.set_phase_deg(180.0)
    assert any(cmd.startswith("C1:BSWV WVTP,SINE,FRQ,60000.000") for cmd in tr3.history)
    assert "C1:BSWV PHSE,180.0" in tr3.history


def test_instrument_manager_dry_run_lifecycle() -> None:
    frame = encode_wwvb_frame(datetime(2026, 12, 9, 13, 6, tzinfo=timezone.utc))
    logs: list[str] = []
    mgr = InstrumentManager(lambda: (frame, 2.15, 0.0), on_log=logs.append)

    st = mgr.connect(InstrumentConfig(model="sdg2042x", transport=TransportKind.DRY_RUN))
    assert st.connected is True
    assert "SDG2042X" in st.idn

    ok, _msg = mgr.start_keying()
    assert ok is True
    mgr.stop_keying()
    mgr.disconnect()
    assert mgr.state.connected is False
    assert len(logs) > 3
