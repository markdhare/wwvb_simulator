/**
 * Main UI controller for the WWVB 60 kHz Pocket Transceiver (GitHub Pages).
 */

import {
  DST_CODES,
  PM_TRANSITION_OFFSET_S,
  WWVBStreamDecoder,
  dayOfYearUTC,
  encodeWWVBFrame,
} from "./wwvb.js";
import { TX_PRESETS, WebAudioTransmitter } from "./audio_tx.js";
import { WebAudioReceiver } from "./audio_rx.js";

const $ = (id) => document.getElementById(id);

// --- Global App State ---
let activeTab = "tx";
let netOffsetMs = 0; // Optional HTTPS network time offset (true - Date.now())
let netSynced = false;
let wakeLock = null;

// TX State
let txLiveMode = true;
let txManualMinMs = Math.floor(Date.now() / 60000) * 60000;
let txManualAnchorPerf = performance.now();
let txSelectedSec = null;
let txCachedKey = "";
let txCachedFrame = null;
let txLastSyncedMinuteMs = -1;

const transmitter = new WebAudioTransmitter();

// RX State
const decoder = new WWVBStreamDecoder("am_pm");
let rxLastTickPerf = 0;
const receiver = new WebAudioReceiver((secEvt) => {
  rxLastTickPerf = performance.now();
  decoder.pushSecond(secEvt);
});

// --- Wake Lock Helper ---
async function updateWakeLock() {
  const needed = transmitter.running || receiver.running;
  if (needed && !wakeLock && navigator.wakeLock) {
    try {
      wakeLock = await navigator.wakeLock.request("screen");
      wakeLock.addEventListener("release", () => { wakeLock = null; });
    } catch (_) {
      // Ignore unsupported/background wake lock denials
    }
  } else if (!needed && wakeLock) {
    try { await wakeLock.release(); } catch (_) {}
    wakeLock = null;
  }
}

function setStatus(msg) {
  $("status-bar").textContent = msg;
}

function pad2(n) {
  return String(n).padStart(2, "0");
}

function formatUtcFull(ms) {
  const d = new Date(ms);
  const y = d.getUTCFullYear();
  const mo = pad2(d.getUTCMonth() + 1);
  const da = pad2(d.getUTCDate());
  const h = pad2(d.getUTCHours());
  const m = pad2(d.getUTCMinutes());
  const s = pad2(d.getUTCSeconds());
  const tenth = Math.floor(d.getUTCMilliseconds() / 100);
  return `${y}-${mo}-${da}  ${h}:${m}:${s}.${tenth} UTC`;
}

// --- TX Helpers ---
function getTxConfig() {
  const preset = TX_PRESETS.find((p) => p.id === $("tx-preset").value) || TX_PRESETS[0];
  const customHz = Math.max(200, Math.min(22000, Number($("tx-custom-hz").value) || preset.freq));
  return {
    freq: customHz,
    harmonic: preset.harmonic,
    square: preset.square,
    gain: Number($("tx-gain").value) / 100,
    amDepthDb: Number($("tx-depth").value),
    enableAm: $("tx-en-am").checked,
    enablePm: $("tx-en-pm").checked,
    edgeMs: 3.0,
  };
}

function getTxFrameAndTime() {
  const allowExt = $("tx-ext-pm").checked;
  let minuteMs, secInMin;
  if (txLiveMode) {
    const nowMs = Date.now() + netOffsetMs;
    minuteMs = Math.floor(nowMs / 60000) * 60000;
    secInMin = (nowMs - minuteMs) / 1000;
  } else {
    minuteMs = txManualMinMs;
    secInMin = ((performance.now() - txManualAnchorPerf) / 1000) % 60;
  }

  const key = `${minuteMs}:${allowExt}`;
  if (key !== txCachedKey) {
    txCachedFrame = encodeWWVBFrame(new Date(minuteMs), { allowExtendedPM: allowExt });
    txCachedKey = key;
    rebuildBitGrid(txCachedFrame);
  }
  return { frame: txCachedFrame, secInMin };
}

function rebuildBitGrid(frame) {
  const grid = $("tx-bit-grid");
  if (grid.childElementCount !== 60) {
    grid.innerHTML = "";
    for (let s = 0; s < 60; s++) {
      const cell = document.createElement("div");
      cell.className = "bit-cell";
      cell.dataset.sec = String(s);
      cell.innerHTML = `
        <div class="bit-top"><span class="bit-sec">${pad2(s)}</span><span class="bit-am"></span></div>
        <div class="bit-bot"><span class="bit-pm-lbl"></span><span class="bit-pm"></span></div>`;
      cell.addEventListener("click", () => {
        txSelectedSec = txSelectedSec === s ? null : s;
        updateGridSelection();
      });
      grid.appendChild(cell);
    }
  }

  for (let s = 0; s < 60; s++) {
    const cell = grid.children[s];
    const amSym = frame.am[s];
    const pmBit = frame.pm[s];
    const amEl = cell.querySelector(".bit-am");
    amEl.textContent = amSym;
    amEl.className = `bit-am ${amSym === "M" ? "M" : amSym === "1" ? "b1" : "b0"}`;

    cell.querySelector(".bit-pm-lbl").textContent = frame.pmMeta[s].label;
    const pmEl = cell.querySelector(".bit-pm");
    pmEl.textContent = String(pmBit);
    pmEl.className = `bit-pm ${pmBit ? "p1" : "p0"}`;
  }
  updateGridSelection();
}

function updateGridSelection() {
  const grid = $("tx-bit-grid");
  for (let s = 0; s < 60; s++) {
    grid.children[s].classList.toggle("selected", s === txSelectedSec);
  }
}

function drawTxPulseBar(subS, amDropS, pmBit) {
  const canvas = $("tx-pulse-canvas");
  const ctx = canvas.getContext("2d");
  const w = canvas.width, h = canvas.height;
  ctx.clearRect(0, 0, w, h);

  const bx = 4, by = 4, bw = w - 8, bh = 16;
  ctx.fillStyle = "#0c0f13";
  ctx.fillRect(bx, by, bw, bh);

  // Low (-17 dB) zone
  ctx.fillStyle = "#5a1a1a";
  ctx.fillRect(bx, by, bw * amDropS, bh);

  // High (0 dB) zone
  ctx.fillStyle = "#3a2910";
  ctx.fillRect(bx + bw * amDropS, by, bw * (1 - amDropS), bh);

  // Swept progress
  ctx.fillStyle = subS < amDropS ? "rgba(239,68,68,0.85)" : "rgba(245,166,35,0.85)";
  ctx.fillRect(bx, by + 2, bw * subS, bh - 4);

  // PM +0.100s line
  ctx.strokeStyle = "#2dd4bf";
  ctx.lineWidth = 2;
  ctx.beginPath();
  ctx.moveTo(bx + bw * 0.1, by - 2);
  ctx.lineTo(bx + bw * 0.1, by + bh + 2);
  ctx.stroke();

  // Ticks
  ctx.strokeStyle = "#677384";
  ctx.lineWidth = 1;
  ctx.font = "10px Consolas, monospace";
  ctx.fillStyle = "#9aa5b4";
  ctx.textBaseline = "top";
  for (const [m, lbl] of [[0, "0.0s"], [0.1, ".1"], [0.2, ".2"], [0.5, ".5"], [0.8, ".8"], [1.0, "1.0s"]]) {
    const x = bx + bw * m;
    ctx.fillStyle = m === 0.1 ? "#2dd4bf" : "#8090a4";
    ctx.textAlign = m === 0 ? "left" : m === 1 ? "right" : "center";
    ctx.fillText(lbl, x, by + bh + 3);
  }

  // Cursor needle
  ctx.strokeStyle = "#ffffff";
  ctx.lineWidth = 2;
  ctx.beginPath();
  ctx.moveTo(bx + bw * subS, by - 1);
  ctx.lineTo(bx + bw * subS, by + bh + 1);
  ctx.stroke();
}

// --- RX Canvas Renderers ---
function drawRxScope(snap) {
  const canvas = $("rx-scope-canvas");
  const ctx = canvas.getContext("2d");
  const w = canvas.width, h = canvas.height;
  ctx.fillStyle = "#101317";
  ctx.fillRect(0, 0, w, h);

  const px = 38, py = 8, pw = w - 46, ph = h - 16;
  const amTop = py, amBot = py + ph * 0.48;
  const pmTop = py + ph * 0.58, pmBot = py + ph;
  const pmMid = (pmTop + pmBot) * 0.5;

  // Graticule
  ctx.strokeStyle = "#1f262e";
  ctx.lineWidth = 1;
  for (let i = 1; i < 8; i++) {
    const gx = px + pw * (i / 8);
    ctx.beginPath(); ctx.moveTo(gx, py); ctx.lineTo(gx, py + ph); ctx.stroke();
  }
  ctx.strokeStyle = "#29323e";
  ctx.setLineDash([4, 4]);
  ctx.beginPath(); ctx.moveTo(px, amBot); ctx.lineTo(px + pw, amBot); ctx.stroke();
  ctx.beginPath(); ctx.moveTo(px, pmMid); ctx.lineTo(px + pw, pmMid); ctx.stroke();
  ctx.setLineDash([]);

  ctx.font = "bold 11px Consolas, monospace";
  ctx.textAlign = "right";
  ctx.fillStyle = "#f5a623"; ctx.fillText("ENV", px - 5, amTop + 11);
  ctx.fillStyle = "#2dd4bf"; ctx.fillText("BPSK", px - 5, pmMid + 4);

  const env = snap.env;
  const iRot = snap.iRot;
  const n = env.length;
  if (n < 2) return;

  // Vertical locked 1 Hz PPS tick lines
  ctx.strokeStyle = "rgba(255,255,255,0.65)";
  ctx.setLineDash([3, 3]);
  for (const ti of snap.ticks) {
    const tx = px + pw * (ti / (n - 1));
    ctx.beginPath(); ctx.moveTo(tx, py); ctx.lineTo(tx, py + ph); ctx.stroke();
  }
  ctx.setLineDash([]);

  // Envelope
  let maxEnv = Math.max(snap.envHigh * 1.15, 1e-5);
  for (let i = 0; i < n; i++) if (env[i] > maxEnv) maxEnv = env[i];

  const midThresh = 0.5 * (snap.envHigh + snap.envLow);
  const yThr = amBot - Math.min(1, midThresh / maxEnv) * (amBot - amTop);
  ctx.strokeStyle = "#6b4610";
  ctx.setLineDash([4, 4]);
  ctx.beginPath(); ctx.moveTo(px, yThr); ctx.lineTo(px + pw, yThr); ctx.stroke();
  ctx.setLineDash([]);

  ctx.strokeStyle = "#f5a623";
  ctx.lineWidth = 2;
  ctx.beginPath();
  for (let i = 0; i < n; i++) {
    const x = px + pw * (i / (n - 1));
    const y = amBot - Math.min(1, env[i] / maxEnv) * (amBot - amTop);
    if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
  }
  ctx.stroke();

  // Costas BPSK I-channel
  let maxI = Math.max(snap.envHigh * 1.1, 1e-5);
  for (let i = 0; i < n; i++) if (Math.abs(iRot[i]) > maxI) maxI = Math.abs(iRot[i]);
  const pmHalf = (pmBot - pmTop) * 0.45;
  ctx.strokeStyle = "#2dd4bf";
  ctx.lineWidth = 1.8;
  ctx.beginPath();
  for (let i = 0; i < n; i++) {
    const x = px + pw * (i / (n - 1));
    const y = pmMid - Math.max(-1, Math.min(1, iRot[i] / maxI)) * pmHalf;
    if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
  }
  ctx.stroke();
}

function drawRxRibbon(amBits, pmBits, curSec) {
  const canvas = $("rx-ribbon-canvas");
  const ctx = canvas.getContext("2d");
  const w = canvas.width, h = canvas.height;
  ctx.fillStyle = "#101317";
  ctx.fillRect(0, 0, w, h);

  const padX = 28, padY = 4;
  const cols = 30, rows = 2;
  const cw = (w - padX - 4) / cols;
  const rh = (h - padY * 2 - 4) / rows;

  ctx.textAlign = "center";
  ctx.textBaseline = "middle";

  for (let row = 0; row < rows; row++) {
    const ry = padY + row * (rh + 4);
    ctx.font = "bold 9px Consolas, monospace";
    ctx.fillStyle = "#f5a623"; ctx.fillText(`${pad2(row * 30)}A`, 13, ry + rh * 0.27);
    ctx.fillStyle = "#2dd4bf"; ctx.fillText(`${pad2(row * 30)}P`, 13, ry + rh * 0.75);

    for (let col = 0; col < cols; col++) {
      const idx = row * 30 + col;
      const rx = padX + col * cw;
      const isCur = idx === curSec;

      ctx.fillStyle = isCur ? "#2a2416" : "#161b21";
      ctx.fillRect(rx + 0.5, ry, cw - 1, rh);
      ctx.strokeStyle = isCur ? "#f5a623" : "#252c35";
      ctx.lineWidth = isCur ? 1.5 : 0.8;
      ctx.strokeRect(rx + 0.5, ry, cw - 1, rh);

      const a = amBits[idx] || ".";
      const p = pmBits[idx] || ".";
      ctx.font = "bold 10px Consolas, monospace";
      ctx.fillStyle = a === "M" ? "#ef4444" : a === "1" ? "#f5a623" : a === "0" ? "#9aa5b4" : "#38414e";
      ctx.fillText(a, rx + cw * 0.5, ry + rh * 0.28);

      ctx.fillStyle = p === "1" ? "#2dd4bf" : p === "0" ? "#6d8196" : "#38414e";
      ctx.fillText(p, rx + cw * 0.5, ry + rh * 0.76);
    }
  }
}

// --- Main Animation Frame Loop ---
function renderFrame() {
  if (activeTab === "tx") {
    const { frame, secInMin } = getTxFrameAndTime();
    const secIdx = Math.floor(secInMin) % 60;
    const subS = secInMin - Math.floor(secInMin);
    const amDropS = frame.amDrops[secIdx];
    const amIsLow = subS < amDropS;
    const activePm = subS < PM_TRANSITION_OFFSET_S ? (secIdx > 0 ? frame.pm[secIdx - 1] : 0) : frame.pm[secIdx];

    // Re-sync worklet at minute boundary rollover
    if (transmitter.running && frame.minuteMs !== txLastSyncedMinuteMs) {
      txLastSyncedMinuteMs = frame.minuteMs;
      transmitter.syncFrame();
    }

    // LEDs
    const ppsFlash = subS < 0.14;
    $("tx-led-pps").className = `led ${ppsFlash ? "green" : "amber-dim"}`;
    $("tx-led-pps-val").textContent = ppsFlash ? "PULSE" : `:${pad2(secIdx)}`;

    $("tx-led-am").className = `led ${amIsLow ? "red-dim" : "amber"}`;
    $("tx-led-am-val").textContent = amIsLow ? `-${$("tx-depth").value}dB` : "0 dB";

    $("tx-led-pm").className = `led ${activePm ? "cyan" : "blue-dim"}`;
    $("tx-led-pm-val").textContent = activePm ? "180°" : "0°";

    $("tx-led-audio").className = `led ${transmitter.running ? "green" : ""}`;
    $("tx-led-audio-val").textContent = transmitter.running ? "LIVE" : "IDLE";

    // VFD
    const dispMs = frame.minuteMs + secInMin * 1000;
    $("tx-vfd-time").textContent = formatUtcFull(dispMs);
    const pmTag = frame.pmExtended ? "EXT 6-MIN" : "REG 1-MIN";
    $("tx-vfd-meta").textContent =
      `DOY ${String(frame.doy).padStart(3, "0")} | MOC:${frame.timeMin26} | ${frame.dstLabel} | ${pmTag}`;
    $("tx-pulse-lbl").textContent =
      `SEC :${pad2(secIdx)}  AM=${frame.am[secIdx]} (${Math.round(amDropS * 1000)}ms)  PM=${activePm ? "180°" : "0°"}`;
    drawTxPulseBar(subS, amDropS, activePm);

    // Highlight active cell in 60s grid
    const grid = $("tx-bit-grid");
    if (grid.childElementCount === 60) {
      for (let s = 0; s < 60; s++) {
        grid.children[s].classList.toggle("active", s === secIdx);
      }
    }

    const inspSec = txSelectedSec !== null ? txSelectedSec : secIdx;
    const tag = txSelectedSec !== null ? "PINNED" : "LIVE";
    $("tx-inspector").textContent =
      `[${tag} :${pad2(inspSec)}]  AM=${frame.am[inspSec]} (${Math.round(frame.amDrops[inspSec] * 1000)}ms) ` +
      `[${frame.amMeta[inspSec].label}]  ||  PM=${frame.pm[inspSec]} (${frame.pm[inspSec] ? "180°" : "0°"}) ` +
      `[${frame.pmMeta[inspSec].label}]`;
  } else {
    const snap = receiver.demod.snapshot();
    const st = decoder.state;

    // RX LEDs
    $("rx-led-carrier").className = `led ${receiver.running && snap.carrierDetected ? "green" : ""}`;
    $("rx-led-carrier-val").textContent = receiver.running
      ? (snap.carrierDetected ? `${snap.snrDb >= 0 ? "+" : ""}${snap.snrDb.toFixed(0)}dB` : "NO SIG")
      : "IDLE";

    const ppsFlash = performance.now() - rxLastTickPerf < 180;
    $("rx-led-pps").className = `led ${snap.tickLocked ? (ppsFlash ? "amber" : "amber-dim") : ""}`;
    $("rx-led-pps-val").textContent = snap.tickLocked ? (ppsFlash ? "PPS!" : "LOCK") : "---";

    $("rx-led-am").className = `led ${st.amLocked ? "amber" : ""}`;
    $("rx-led-am-val").textContent = st.amLocked ? "LOCK" : "---";

    $("rx-led-pm").className = `led ${st.pmLocked ? "cyan" : ""}`;
    $("rx-led-pm-val").textContent = st.pmLocked ? "LOCK" : "---";

    // RX VFD
    const nowUtcMs = decoder.currentUtcMs();
    if (st.locked && nowUtcMs !== null) {
      const d = new Date(nowUtcMs);
      $("rx-vfd-time").textContent = formatUtcFull(nowUtcMs);
      const doy = dayOfYearUTC(d);
      const dstLbl = (DST_CODES[st.dstKey] || DST_CODES.NOT_IN_EFFECT).code;
      const offStr = `${st.clockOffsetMs >= 0 ? "+" : ""}${st.clockOffsetMs.toFixed(0)} ms`;
      const agree = st.sourcesAgree ? "AM+PM OK" : (st.pmLocked && !st.amLocked ? "PM" : "AM");
      $("rx-vfd-meta").textContent = `DEV Δ: ${offStr} | DOY ${String(doy).padStart(3, "0")} | DST:${dstLbl} | ${agree} | RX:${st.decodedCount}`;
      $("rx-vfd-status").textContent = st.statusText;
    } else {
      $("rx-vfd-time").textContent = "---- -- --  --:--:--.- UTC";
      $("rx-vfd-meta").textContent = "DEV Δ: --- ms | DOY --- | DST: --- | RX: 0";
      if (!receiver.running) $("rx-vfd-status").textContent = "IDLE — TUNE FREQUENCY & TAP LISTEN";
      else if (!snap.carrierDetected) $("rx-vfd-status").textContent = `LISTENING @ ${$("rx-custom-hz").value} Hz — WAITING FOR CARRIER...`;
      else if (!snap.tickLocked) $("rx-vfd-status").textContent = "CARRIER DETECTED — LOCKING 1 Hz PPS EDGE...";
      else $("rx-vfd-status").textContent = st.statusText;
    }

    $("rx-scope-stats").textContent =
      `SNR: ${snap.snrDb >= 0 ? "+" : ""}${snap.snrDb.toFixed(1)} dB   Δf: ${snap.carrierOffsetHz >= 0 ? "+" : ""}${snap.carrierOffsetHz.toFixed(2)} Hz`;

    drawRxScope(snap);
    drawRxRibbon(st.amBits, st.pmBits, st.currentSecond);
  }

  requestAnimationFrame(renderFrame);
}

// --- Event Wiring ---
function initUI() {
  // Populate TX presets
  const txSel = $("tx-preset");
  for (const p of TX_PRESETS) {
    const opt = document.createElement("option");
    opt.value = p.id;
    opt.textContent = p.label;
    txSel.appendChild(opt);
  }
  const updateTxHint = () => {
    const p = TX_PRESETS.find((x) => x.id === txSel.value) || TX_PRESETS[0];
    if (p.harmonic === 3) {
      $("tx-hint").textContent = "20 kHz square wave radiates 3rd harmonic at 60 kHz (PM ±60° -> 180°). Hold speaker close to atomic watch/clock.";
    } else if (p.harmonic === 5) {
      $("tx-hint").textContent = "12 kHz square wave radiates 5th harmonic at 60 kHz (PM ±36° -> 180°). Works on 44.1/48 kHz phone speakers.";
    } else if (p.freq >= 16000) {
      $("tx-hint").textContent = "Near-ultrasonic carrier — quiet to most adults; ideal for phone-to-phone or PC-to-phone acoustic sync.";
    } else {
      $("tx-hint").textContent = "Audible sine carrier with -17 dB AM pulses & ±180° BPSK inversion at +100 ms.";
    }
  };
  txSel.addEventListener("change", () => {
    const p = TX_PRESETS.find((x) => x.id === txSel.value) || TX_PRESETS[0];
    $("tx-custom-hz").value = String(p.freq);
    updateTxHint();
    transmitter.updateConfig(getTxConfig());
  });
  updateTxHint();

  // Tabs
  const switchTab = (tab) => {
    activeTab = tab;
    $("tab-tx").classList.toggle("active", tab === "tx");
    $("tab-rx").classList.toggle("active", tab === "rx");
    $("view-tx").classList.toggle("active", tab === "tx");
    $("view-rx").classList.toggle("active", tab === "rx");
  };
  $("tab-tx").addEventListener("click", () => switchTab("tx"));
  $("tab-rx").addEventListener("click", () => switchTab("rx"));

  // TX Live vs Manual
  const setTxLive = (live) => {
    txLiveMode = live;
    $("tx-mode-live").classList.toggle("active", live);
    $("tx-mode-manual").classList.toggle("active", !live);
    $("tx-manual-row").classList.toggle("hidden", live);
    if (!live) {
      txManualMinMs = Math.floor((Date.now() + netOffsetMs) / 60000) * 60000;
      txManualAnchorPerf = performance.now();
      $("tx-manual-dt").value = new Date(txManualMinMs).toISOString().slice(0, 16);
    }
    txCachedKey = "";
    transmitter.syncFrame();
  };
  $("tx-mode-live").addEventListener("click", () => setTxLive(true));
  $("tx-mode-manual").addEventListener("click", () => setTxLive(false));

  $("tx-manual-dt").addEventListener("change", () => {
    const val = $("tx-manual-dt").value;
    if (val) {
      txManualMinMs = Date.parse(`${val}:00Z`);
      txManualAnchorPerf = performance.now();
      txCachedKey = "";
      transmitter.syncFrame();
    }
  });
  const stepManual = (deltaMin) => {
    txManualMinMs += deltaMin * 60000;
    $("tx-manual-dt").value = new Date(txManualMinMs).toISOString().slice(0, 16);
    txCachedKey = "";
    transmitter.syncFrame();
  };
  $("tx-min-prev").addEventListener("click", () => stepManual(-1));
  $("tx-min-next").addEventListener("click", () => stepManual(1));

  // Optional HTTPS network time offset check (best-effort; browsers cannot do raw UDP NTP)
  $("tx-net-sync").addEventListener("click", async () => {
    $("tx-net-lbl").textContent = "CLOCK: CHECKING...";
    try {
      const t0 = performance.now();
      const resp = await fetch("https://timeapi.io/api/time/current/zone?timeZone=UTC", { cache: "no-store" });
      const t1 = performance.now();
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const data = await resp.json();
      const rtt = t1 - t0;
      const serverMs = Date.parse(`${data.dateTime}Z`);
      if (Number.isNaN(serverMs)) throw new Error("Invalid time payload");
      netOffsetMs = serverMs + rtt * 0.5 - Date.now();
      netSynced = true;
      $("tx-net-lbl").textContent = `NET Δ: ${netOffsetMs >= 0 ? "+" : ""}${netOffsetMs.toFixed(0)}ms`;
      setStatus(`HTTPS time check OK (offset ${netOffsetMs >= 0 ? "+" : ""}${netOffsetMs.toFixed(0)} ms, RTT ${rtt.toFixed(0)} ms)`);
      transmitter.syncFrame();
    } catch (err) {
      netOffsetMs = 0;
      netSynced = false;
      $("tx-net-lbl").textContent = "CLOCK: DEVICE";
      setStatus(`Network time check unavailable (${err.message}); using device OS clock.`);
    }
  });

  // TX live parameter updates
  for (const id of ["tx-custom-hz", "tx-depth", "tx-en-am", "tx-en-pm"]) {
    $(id).addEventListener("change", () => transmitter.updateConfig(getTxConfig()));
  }
  $("tx-ext-pm").addEventListener("change", () => {
    txCachedKey = "";
    transmitter.syncFrame();
  });
  $("tx-gain").addEventListener("input", () => {
    $("tx-gain-val").textContent = `${$("tx-gain").value}%`;
    transmitter.updateConfig(getTxConfig());
  });

  // TX Start/Stop
  $("tx-toggle-btn").addEventListener("click", async () => {
    const btn = $("tx-toggle-btn");
    if (transmitter.running) {
      transmitter.stop();
      btn.classList.remove("live");
      btn.textContent = "AUDIO TX: OFF";
      setStatus("Transmitter stopped.");
    } else {
      try {
        const sr = await transmitter.start(getTxFrameAndTime, getTxConfig());
        txLastSyncedMinuteMs = txCachedFrame ? txCachedFrame.minuteMs : -1;
        btn.classList.add("live");
        btn.textContent = "AUDIO TX: LIVE";
        setStatus(`Transmitting @ ${getTxConfig().freq} Hz (Web Audio ${sr} Hz)`);
      } catch (err) {
        setStatus(`TX start failed: ${err.message}`);
      }
    }
    updateWakeLock();
  });

  // Copy AM/PM vectors
  $("tx-copy-btn").addEventListener("click", async () => {
    const { frame } = getTxFrameAndTime();
    const txt = `WWVB ${frame.dateUTC.toISOString().slice(0, 16)}Z\nAM: ${frame.am.join("")}\nPM: ${frame.pm.join("")}\n`;
    try {
      await navigator.clipboard.writeText(txt);
      setStatus("Copied 60-second AM & PM frame vectors.");
    } catch (_) {
      setStatus("Clipboard copy blocked by browser.");
    }
  });

  // RX Controls
  const getRxCfg = () => ({
    carrierHz: Math.max(200, Math.min(22000, Number($("rx-custom-hz").value) || 1000)),
    bandwidthHz: Number($("rx-bw").value) || 40,
    mode: $("rx-mode").value,
  });

  $("rx-preset").addEventListener("change", () => {
    $("rx-custom-hz").value = $("rx-preset").value;
    const c = getRxCfg();
    decoder.setMode(c.mode);
    receiver.updateConfig(c);
  });
  for (const id of ["rx-custom-hz", "rx-bw", "rx-mode"]) {
    $(id).addEventListener("change", () => {
      const c = getRxCfg();
      decoder.setMode(c.mode);
      receiver.updateConfig(c);
    });
  }

  $("rx-toggle-btn").addEventListener("click", async () => {
    const btn = $("rx-toggle-btn");
    if (receiver.running) {
      receiver.stop();
      btn.classList.remove("live");
      btn.textContent = "LISTEN MIC: OFF";
      setStatus("Microphone receiver stopped.");
    } else {
      try {
        const c = getRxCfg();
        decoder.setMode(c.mode);
        const sr = await receiver.start(c);
        btn.classList.add("live");
        btn.textContent = "LISTEN MIC: LIVE";
        setStatus(`Listening @ ${c.carrierHz} Hz (±${c.bandwidthHz} Hz, Mic SR ${sr} Hz)`);
      } catch (err) {
        setStatus(`Mic start failed: ${err.message}`);
      }
    }
    updateWakeLock();
  });

  $("rx-reset-btn").addEventListener("click", () => {
    decoder.reset();
    receiver.demod.reset();
    setStatus("Receiver alignment & time lock reset.");
  });

  // Initial render
  getTxFrameAndTime();
  requestAnimationFrame(renderFrame);
}

initUI();
