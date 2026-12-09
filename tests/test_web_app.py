"""Cross-language verification for the GitHub Pages web app (docs/)."""

from __future__ import annotations

import json
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

import pytest

from wwvb_simulator.wwvb.encoder import encode_wwvb_frame

DOCS_DIR = Path(__file__).resolve().parent.parent / "docs"


def test_docs_web_app_files_exist() -> None:
    for name in ("index.html", "style.css", "wwvb.js", "audio_tx.js", "audio_rx.js", "app.js"):
        assert (DOCS_DIR / name).is_file(), f"Missing docs/{name}"


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js not installed")
def test_js_encoder_matches_python_bit_for_bit() -> None:
    dates = [
        "2024-01-15T12:34:00Z",
        "2024-03-10T05:00:00Z",
        "2024-07-04T23:59:00Z",
        "2024-11-03T18:22:00Z",
        "2026-12-09T13:12:00Z",  # 6-min extended mode
        "2026-07-15T08:44:00Z",  # 6-min extended mode in DST
    ]
    js_script = (
        "import { encodeWWVBFrame } from './docs/wwvb.js';\n"
        f"const dates = {json.dumps(dates)};\n"
        "console.log(JSON.stringify(dates.map(s => {\n"
        "  const f = encodeWWVBFrame(new Date(s));\n"
        "  return { s, am: f.am.join(''), pm: f.pm.join(''), ext: f.pmExtended };\n"
        "})));\n"
    )
    out = subprocess.check_output(
        ["node", "--input-type=module", "-e", js_script],
        cwd=str(DOCS_DIR.parent),
        text=True,
    )
    for row in json.loads(out):
        dt = datetime.fromisoformat(row["s"].replace("Z", "+00:00"))
        py_f = encode_wwvb_frame(dt)
        assert py_f.am_string == row["am"]
        assert py_f.pm_string == row["pm"]
        assert py_f.pm_extended_mode == row["ext"]
