/**
 * Band-Limited Acoustic I/Q Demodulator + 50 ms Edge 1 Hz Correlator + BPSK Costas Loop
 * Pure ES module (runs in Browser Web Audio mic capture AND directly in Node.js tests).
 */

const BASEBAND_RATE_HZ = 100;      // 10 ms per baseband sample
const INTERMEDIATE_RATE_HZ = 200;  // 5 ms per stage-1 sample

const AM_TEMPLATES = {
  "0": Array.from({ length: 100 }, (_, i) => (i < 20 ? 0 : 1)),
  "1": Array.from({ length: 100 }, (_, i) => (i < 50 ? 0 : 1)),
  "M": Array.from({ length: 100 }, (_, i) => (i < 80 ? 0 : 1)),
};

function percentile(arr, p) {
  const s = arr.slice().sort((a, b) => a - b);
  const idx = Math.min(s.length - 1, Math.max(0, Math.floor((p / 100) * (s.length - 1))));
  return s[idx];
}

export class AcousticDemodulatorJS {
  constructor(onSecond = null) {
    this.onSecond = onSecond;
    this.cfg = {
      carrierHz: 1000,
      bandwidthHz: 40,
      sampleRate: 48000,
      mode: "am_pm", // "am_pm" | "am" | "pm"
    };
    this.reset();
  }

  updateConfig(cfg) {
    const changed =
      cfg.carrierHz !== undefined && cfg.carrierHz !== this.cfg.carrierHz ||
      cfg.bandwidthHz !== undefined && cfg.bandwidthHz !== this.cfg.bandwidthHz ||
      cfg.sampleRate !== undefined && cfg.sampleRate !== this.cfg.sampleRate ||
      cfg.mode !== undefined && cfg.mode !== this.cfg.mode;
    Object.assign(this.cfg, cfg);
    if (changed) this.reset();
  }

  reset() {
    this.sampleCursor = 0;
    this.partial = new Float64Array(0);

    this.lpf1Re = 0; this.lpf1Im = 0;
    this.lpf2Re = 0; this.lpf2Im = 0;
    this.noiseRe = 0; this.noiseIm = 0;
    this.decim2 = 0;

    this.bbIndex = 0;
    this.bbEnv = new Array(250).fill(0);
    this.bbIRot = new Array(250).fill(0);
    this.bbTickFlags = new Array(250).fill(false);

    this.sigPowEma = 1e-10;
    this.noisePowEma = 1e-10;
    this.snrDb = -20;
    this.carrierDetected = false;

    this.edgeHist = new Float64Array(BASEBAND_RATE_HZ);
    this.tickBin = 0;
    this.tickLocked = false;
    this.tickLockCount = 0;
    this.lastEmittedIdx = -100;
    this.envHigh = 1e-4;
    this.envLow = 0;

    this.costasPhase = 0;
    this.costasFreq = 0;
    this.costasAlpha = 0.14;
    this.costasBeta = 0.008;
  }

  processAudio(samples, endDateMs = Date.now(), endPerfMs = performance.now()) {
    const sr = this.cfg.sampleRate;
    const step200 = Math.max(1, Math.floor(sr / INTERMEDIATE_RATE_HZ));
    const nIn = samples.length;
    const prevLen = this.partial.length;
    const totalLen = prevLen + nIn;
    const buf = new Float64Array(totalLen);
    if (prevLen > 0) buf.set(this.partial, 0);
    buf.set(samples, prevLen);

    const nBlocks = Math.floor(totalLen / step200);
    if (nBlocks === 0) {
      this.partial = buf;
      return [];
    }

    const usableLen = nBlocks * step200;
    this.partial = buf.slice(usableLen);

    const carrierHz = this.cfg.carrierHz;
    const noiseHz = carrierHz + 450 < sr * 0.48 ? carrierHz + 350 : Math.max(150, carrierHz - 350);
    const wSig = (-2 * Math.PI * carrierHz) / sr;
    const wNoise = (-2 * Math.PI * noiseHz) / sr;

    const bw = Math.max(10, Math.min(90, this.cfg.bandwidthHz));
    const lpfA = 1 - Math.exp((-2 * Math.PI * bw) / INTERMEDIATE_RATE_HZ);

    const totalDurMs = (usableLen / sr) * 1000;
    const startDateMs = endDateMs - totalDurMs;
    const startPerfMs = endPerfMs - totalDurMs;

    const emitted = [];
    for (let b = 0; b < nBlocks; b++) {
      let sRe = 0, sIm = 0, nRe = 0, nIm = 0;
      const base = b * step200;
      for (let j = 0; j < step200; j++) {
        const x = buf[base + j];
        const idx = this.sampleCursor + base + j;
        const ps = wSig * idx;
        const pn = wNoise * idx;
        sRe += x * Math.cos(ps);
        sIm += x * Math.sin(ps);
        nRe += x * Math.cos(pn);
        nIm += x * Math.sin(pn);
      }
      const inv = 1 / step200;
      sRe *= inv; sIm *= inv;
      nRe *= inv; nIm *= inv;

      this.lpf1Re += lpfA * (sRe - this.lpf1Re);
      this.lpf1Im += lpfA * (sIm - this.lpf1Im);
      this.lpf2Re += lpfA * (this.lpf1Re - this.lpf2Re);
      this.lpf2Im += lpfA * (this.lpf1Im - this.lpf2Im);
      this.noiseRe += lpfA * (nRe - this.noiseRe);
      this.noiseIm += lpfA * (nIm - this.noiseIm);

      this.decim2 ^= 1;
      if (this.decim2 === 0) {
        const tOffMs = (((b + 1) * step200) / sr) * 1000;
        const evt = this._step100Hz(
          this.lpf2Re, this.lpf2Im,
          this.noiseRe, this.noiseIm,
          startDateMs + tOffMs,
          startPerfMs + tOffMs
        );
        if (evt) {
          emitted.push(evt);
          if (this.onSecond) this.onSecond(evt);
        }
      }
    }
    this.sampleCursor += usableLen;
    return emitted;
  }

  _step100Hz(re, im, nRe, nIm, tickDateMs, tickPerfMs) {
    const sigP = re * re + im * im;
    const mag = Math.sqrt(sigP);
    const noiseP = nRe * nRe + nIm * nIm + 1e-12;

    if (sigP > this.sigPowEma) this.sigPowEma = 0.85 * this.sigPowEma + 0.15 * sigP;
    else this.sigPowEma = 0.992 * this.sigPowEma + 0.008 * sigP;
    this.noisePowEma = 0.97 * this.noisePowEma + 0.03 * noiseP;

    this.snrDb = 10 * Math.log10(Math.max(this.sigPowEma, 1e-12) / Math.max(this.noisePowEma, 1e-12));
    this.carrierDetected = this.snrDb > 6.0 && this.sigPowEma > 1e-9;

    // 2nd-order BPSK Costas loop
    const c = Math.cos(-this.costasPhase);
    const s = Math.sin(-this.costasPhase);
    const iVal = re * c - im * s;
    const qVal = re * s + im * c;

    const ampThresh = Math.max(1e-6, 0.35 * this.envHigh);
    if (this.carrierDetected && mag >= ampThresh) {
      const signI = iVal >= 0 ? 1 : -1;
      const err = Math.atan2(signI * qVal, Math.abs(iVal) + 1e-9);
      this.costasFreq += this.costasBeta * err;
      const maxRad = (2 * Math.PI * 18) / BASEBAND_RATE_HZ;
      this.costasFreq = Math.max(-maxRad, Math.min(maxRad, this.costasFreq));
      this.costasPhase += this.costasFreq + this.costasAlpha * err;
    } else {
      this.costasPhase += this.costasFreq;
    }
    this.costasPhase = ((((this.costasPhase + Math.PI) % (2 * Math.PI)) + 2 * Math.PI) % (2 * Math.PI)) - Math.PI;

    this.bbEnv.push(mag);
    if (this.bbEnv.length > 250) this.bbEnv.shift();
    this.bbIRot.push(iVal);
    if (this.bbIRot.length > 250) this.bbIRot.shift();

    const curIdx = this.bbIndex++;
    const nEnv = this.bbEnv.length;

    if (nEnv >= 35 && this.carrierDetected) {
      if (this.cfg.mode === "pm") {
        let prevI = 0, nextI = 0;
        for (let j = 0; j < 6; j++) {
          prevI += this.bbIRot[nEnv - 16 + j];
          nextI += this.bbIRot[nEnv - 10 + j];
        }
        prevI /= 6; nextI /= 6;
        const flip = Math.max(0, -(prevI * nextI)) / (this.sigPowEma + 1e-10);
        const bin = ((curIdx - 20) % 100 + 100) % 100;
        this.edgeHist[bin] = 0.88 * this.edgeHist[bin] + 0.12 * Math.min(2, flip);
      } else {
        let prevHi = 0, nextLo = 0;
        for (let j = 0; j < 5; j++) {
          prevHi += this.bbEnv[nEnv - 12 + j];
          nextLo += this.bbEnv[nEnv - 6 + j];
        }
        prevHi /= 5; nextLo /= 5;
        const edge = Math.max(0, (prevHi - nextLo) / (prevHi + 1e-7));
        const bin = ((curIdx - 7) % 100 + 100) % 100;
        this.edgeHist[bin] = 0.84 * this.edgeHist[bin] + 0.16 * edge;
      }
    }

    if (curIdx % 10 === 0 && curIdx >= 150) {
      let bestBin = 0, peak = -1, mean = 0;
      for (let i = 0; i < 100; i++) {
        const v = this.edgeHist[i];
        mean += v;
        if (v > peak) { peak = v; bestBin = i; }
      }
      mean /= 100;
      let varSum = 0;
      for (let i = 0; i < 100; i++) {
        const d = this.edgeHist[i] - mean;
        varSum += d * d;
      }
      const std = Math.sqrt(varSum / 100) + 1e-6;
      const med = percentile(Array.from(this.edgeHist), 50);
      const zScore = (peak - med) / std;

      if (this.carrierDetected && zScore > 2.4 && peak > 0.08) {
        const dist = Math.min((bestBin - this.tickBin + 100) % 100, (this.tickBin - bestBin + 100) % 100);
        if (!this.tickLocked || dist <= 2 || zScore > 4.0) this.tickBin = bestBin;
        this.tickLockCount = Math.min(20, this.tickLockCount + 1);
        this.tickLocked = this.tickLockCount >= 2;
      } else {
        this.tickLockCount = Math.max(0, this.tickLockCount - 1);
        if (this.tickLockCount === 0) this.tickLocked = false;
      }
    }

    const isTick =
      this.tickLocked &&
      curIdx % 100 === this.tickBin &&
      curIdx - this.lastEmittedIdx >= 85 &&
      this.bbEnv.length >= 100;

    this.bbTickFlags.push(isTick);
    if (this.bbTickFlags.length > 250) this.bbTickFlags.shift();
    if (!isTick) return null;

    this.lastEmittedIdx = curIdx;
    const secEnv = this.bbEnv.slice(-100);
    const secI = this.bbIRot.slice(-100);

    // AM classification
    const hi = percentile(secEnv.slice(82, 98), 70);
    const lo = percentile(secEnv.slice(3, 17), 30);
    if (hi > 1e-7) {
      this.envHigh = 0.7 * this.envHigh + 0.3 * hi;
      this.envLow = 0.7 * this.envLow + 0.3 * Math.min(lo, hi * 0.85);
    }
    const span = Math.max(this.envHigh - this.envLow, 1e-7);
    const norm = secEnv.map((v) => Math.max(0, Math.min(1, (v - this.envLow) / span)));

    let bestSym = "0", bestErr = 999;
    for (const [sym, tmpl] of Object.entries(AM_TEMPLATES)) {
      let err = 0;
      for (let i = 15; i < 88; i++) err += Math.abs(norm[i] - tmpl[i]);
      err /= 73;
      if (err < bestErr) { bestErr = err; bestSym = sym; }
    }

    // PM classification
    let num = 0, den = 1e-9;
    for (let i = 16; i < 96; i++) {
      num += secI[i] * secEnv[i];
      den += secEnv[i];
    }
    const pmSoft = Math.max(-2, Math.min(2, (num / den) / Math.max(this.envHigh, 1e-6)));
    const pmBit = pmSoft >= 0 ? 1 : 0;

    return {
      endDateMs: tickDateMs,
      endPerfMs: tickPerfMs,
      amSymbol: bestSym,
      pmBit,
      pmSoft,
      snrDb: this.snrDb,
      carrierOffsetHz: (this.costasFreq * BASEBAND_RATE_HZ) / (2 * Math.PI),
    };
  }

  snapshot() {
    const env = this.bbEnv.slice(-200);
    const iRot = this.bbIRot.slice(-200);
    const flags = this.bbTickFlags.slice(-200);
    const ticks = [];
    for (let i = 0; i < flags.length; i++) if (flags[i]) ticks.push(i);
    return {
      carrierDetected: this.carrierDetected,
      tickLocked: this.tickLocked,
      snrDb: this.snrDb,
      carrierOffsetHz: (this.costasFreq * BASEBAND_RATE_HZ) / (2 * Math.PI),
      envHigh: this.envHigh,
      envLow: this.envLow,
      subsecondS: (((this.bbIndex - this.tickBin) % 100) + 100) % 100 / 100,
      env,
      iRot,
      ticks,
    };
  }
}

export class WebAudioReceiver {
  constructor(onSecond) {
    this.demod = new AcousticDemodulatorJS(onSecond);
    this.ctx = null;
    this.stream = null;
    this.source = null;
    this.proc = null;
    this.running = false;
  }

  async start(cfg) {
    this.stop();
    if (!navigator.mediaDevices?.getUserMedia) {
      throw new Error("Microphone API unavailable (HTTPS required on mobile browsers).");
    }
    this.stream = await navigator.mediaDevices.getUserMedia({
      audio: {
        echoCancellation: false,
        noiseSuppression: false,
        autoGainControl: false,
        channelCount: 1,
      },
    });
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    this.ctx = new AudioCtx();
    if (this.ctx.state === "suspended") await this.ctx.resume();

    this.demod.updateConfig({ ...cfg, sampleRate: this.ctx.sampleRate });
    this.demod.reset();

    this.source = this.ctx.createMediaStreamSource(this.stream);
    // ScriptProcessorNode provides universal cross-browser iOS/Android mic streaming with zero extra setup
    this.proc = this.ctx.createScriptProcessor(2048, 1, 1);
    const silentGain = this.ctx.createGain();
    silentGain.gain.value = 0;

    this.proc.onaudioprocess = (ev) => {
      if (!this.running) return;
      const input = ev.inputBuffer.getChannelData(0);
      this.demod.processAudio(input, Date.now(), performance.now());
    };

    this.source.connect(this.proc);
    this.proc.connect(silentGain);
    silentGain.connect(this.ctx.destination);
    this.running = true;
    return this.ctx.sampleRate;
  }

  updateConfig(cfg) {
    this.demod.updateConfig({ ...cfg, sampleRate: this.ctx ? this.ctx.sampleRate : 48000 });
  }

  stop() {
    this.running = false;
    if (this.proc) { try { this.proc.disconnect(); } catch (_) {} this.proc = null; }
    if (this.source) { try { this.source.disconnect(); } catch (_) {} this.source = null; }
    if (this.stream) {
      for (const t of this.stream.getTracks()) t.stop();
      this.stream = null;
    }
    if (this.ctx) { try { this.ctx.close(); } catch (_) {} this.ctx = null; }
  }
}
