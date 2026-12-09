/**
 * Web Audio API WWVB AM + BPSK Transmitter (Sine audible/near-US + 20k/12k sub-harmonic square).
 * Uses AudioWorkletNode with automatic ScriptProcessorNode fallback for universal mobile compatibility.
 */

export const TX_PRESETS = [
  { id: "aud1000",  label: "1000 Hz — Audible (Sine)",            freq: 1000,  harmonic: 1, square: false },
  { id: "aud600",   label: "600 Hz — Audible (Sine)",             freq: 600,   harmonic: 1, square: false },
  { id: "aud1500",  label: "1500 Hz — Audible (Sine)",            freq: 1500,  harmonic: 1, square: false },
  { id: "aud2000",  label: "2000 Hz — Audible (Sine)",            freq: 2000,  harmonic: 1, square: false },
  { id: "us17500",  label: "17.5 kHz — Near-Ultrasonic (Sine)",   freq: 17500, harmonic: 1, square: false },
  { id: "us18500",  label: "18.5 kHz — Near-Ultrasonic (Sine)",   freq: 18500, harmonic: 1, square: false },
  { id: "us19000",  label: "19.0 kHz — Near-Ultrasonic (Sine)",   freq: 19000, harmonic: 1, square: false },
  { id: "sub20k",   label: "20 kHz Sq — 3rd Harm -> 60 kHz Watch", freq: 20000, harmonic: 3, square: true  },
  { id: "sub12k",   label: "12 kHz Sq — 5th Harm -> 60 kHz Watch", freq: 12000, harmonic: 5, square: true  },
];

function smoothStep(x, edgeS) {
  if (edgeS <= 0) return x >= 0 ? 1.0 : 0.0;
  const u = Math.max(0, Math.min(1, x / edgeS));
  return 0.5 - 0.5 * Math.cos(Math.PI * u);
}

/**
 * Pure JS sample generator (shared by ScriptProcessor fallback and Node.js unit tests).
 */
export function synthesizeBlockJS(out, {
  sampleRate,
  startSecInMin,
  phaseOriginSec,
  amDrops,
  pmBits,
  prevMinLastPm = 0,
  freq = 1000,
  harmonic = 1,
  square = false,
  gain = 0.75,
  amDepthDb = 17.0,
  enableAm = true,
  enablePm = true,
  edgeMs = 3.0,
}) {
  const amLow = Math.pow(10, -Math.abs(amDepthDb) / 20);
  const edgeS = Math.max(0, edgeMs / 1000);
  const twoPi = 2 * Math.PI;
  const n = out.length;

  for (let i = 0; i < n; i++) {
    const dt = i / sampleRate;
    const tMin = ((startSecInMin + dt) % 60 + 60) % 60;
    const secIdx = Math.min(59, Math.floor(tMin));
    const sub = tMin - secIdx;

    let env = 1.0;
    if (enableAm) {
      const drop = amDrops[secIdx];
      const fall = 1.0 - smoothStep(sub, edgeS);
      const rise = smoothStep(sub - drop, edgeS);
      const highFrac = Math.max(0, Math.min(1, fall + rise));
      env = amLow + (1.0 - amLow) * highFrac;
    }

    let pmVal = 0.0;
    if (enablePm) {
      const curPm = pmBits[secIdx];
      const prvPm = secIdx > 0 ? pmBits[secIdx - 1] : prevMinLastPm;
      const blend = smoothStep(sub - 0.1, edgeS);
      pmVal = prvPm + (curPm - prvPm) * blend;
    }

    const phaseShift = (Math.PI / harmonic) * pmVal;
    const phase = twoPi * freq * (phaseOriginSec + dt) + phaseShift;
    let carrier;
    if (square) {
      const pm = ((phase + 1e-9) % twoPi + twoPi) % twoPi;
      carrier = pm < Math.PI ? 1.0 : -1.0;
    } else {
      carrier = Math.sin(phase);
    }
    out[i] = carrier * env * gain;
  }
}

const WORKLET_CODE = `
class WWVBTxProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this.cfg = {
      freq: 1000, harmonic: 1, square: false, gain: 0.75,
      amDepthDb: 17.0, enableAm: true, enablePm: true, edgeMs: 3.0
    };
    this.amDrops = new Float32Array(60).fill(0.2);
    this.pmBits = new Uint8Array(60);
    this.prevMinLastPm = 0;
    this.anchorSecInMin = 0;
    this.anchorCtxTime = 0;
    this.sampleCursor = 0;

    this.port.onmessage = (ev) => {
      const d = ev.data;
      if (d.cfg) Object.assign(this.cfg, d.cfg);
      if (d.amDrops) this.amDrops = Float32Array.from(d.amDrops);
      if (d.pmBits) this.pmBits = Uint8Array.from(d.pmBits);
      if (typeof d.prevMinLastPm === 'number') this.prevMinLastPm = d.prevMinLastPm;
      if (typeof d.anchorSecInMin === 'number') {
        this.anchorSecInMin = d.anchorSecInMin;
        this.anchorCtxTime = d.anchorCtxTime;
      }
    };
  }

  _smooth(x, edgeS) {
    if (edgeS <= 0) return x >= 0 ? 1.0 : 0.0;
    const u = x < 0 ? 0 : (x > edgeS ? 1 : x / edgeS);
    return 0.5 - 0.5 * Math.cos(Math.PI * u);
  }

  process(_inputs, outputs) {
    const ch = outputs[0]?.[0];
    if (!ch) return true;
    const n = ch.length;
    const sr = sampleRate;
    const c = this.cfg;
    const amLow = Math.pow(10, -Math.abs(c.amDepthDb) / 20);
    const edgeS = Math.max(0, c.edgeMs / 1000);
    const twoPi = 2 * Math.PI;
    const baseSec = this.anchorSecInMin + (currentTime - this.anchorCtxTime);

    for (let i = 0; i < n; i++) {
      const tMin = ((baseSec + i / sr) % 60 + 60) % 60;
      const secIdx = Math.min(59, Math.floor(tMin));
      const sub = tMin - secIdx;

      let env = 1.0;
      if (c.enableAm) {
        const drop = this.amDrops[secIdx];
        const fall = 1.0 - this._smooth(sub, edgeS);
        const rise = this._smooth(sub - drop, edgeS);
        const highFrac = Math.max(0, Math.min(1, fall + rise));
        env = amLow + (1.0 - amLow) * highFrac;
      }

      let pmVal = 0.0;
      if (c.enablePm) {
        const curPm = this.pmBits[secIdx];
        const prvPm = secIdx > 0 ? this.pmBits[secIdx - 1] : this.prevMinLastPm;
        const blend = this._smooth(sub - 0.1, edgeS);
        pmVal = prvPm + (curPm - prvPm) * blend;
      }

      const phaseShift = (Math.PI / c.harmonic) * pmVal;
      const tPhase = (this.sampleCursor + i) / sr;
      const phase = twoPi * c.freq * tPhase + phaseShift;
      let carrier;
      if (c.square) {
        const pm = ((phase + 1e-9) % twoPi + twoPi) % twoPi;
        carrier = pm < Math.PI ? 1.0 : -1.0;
      } else {
        carrier = Math.sin(phase);
      }
      ch[i] = carrier * env * c.gain;
    }
    this.sampleCursor += n;
    // Duplicate to right channel if stereo output exists
    const chR = outputs[0]?.[1];
    if (chR) chR.set(ch);
    return true;
  }
}
registerProcessor('wwvb-tx-processor', WWVBTxProcessor);
`;

export class WebAudioTransmitter {
  constructor() {
    this.ctx = null;
    this.node = null;
    this.running = false;
    this.cfg = {
      freq: 1000,
      harmonic: 1,
      square: false,
      gain: 0.75,
      amDepthDb: 17.0,
      enableAm: true,
      enablePm: true,
      edgeMs: 3.0,
    };
    this._frameProvider = null;
    this._sampleCursor = 0;
  }

  async start(frameProvider, cfg) {
    this.stop();
    this._frameProvider = frameProvider;
    Object.assign(this.cfg, cfg);

    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    this.ctx = new AudioCtx({ sampleRate: 48000 });
    if (this.ctx.state === "suspended") await this.ctx.resume();

    if (this.ctx.audioWorklet) {
      const blob = new Blob([WORKLET_CODE], { type: "application/javascript" });
      const url = URL.createObjectURL(blob);
      try {
        await this.ctx.audioWorklet.addModule(url);
      } finally {
        URL.revokeObjectURL(url);
      }
      this.node = new AudioWorkletNode(this.ctx, "wwvb-tx-processor", {
        numberOfInputs: 0,
        numberOfOutputs: 1,
        outputChannelCount: [2],
      });
      this.node.connect(this.ctx.destination);
      this.running = true;
      this.syncFrame();
    } else {
      // Fallback for older browsers without AudioWorklet
      const proc = this.ctx.createScriptProcessor(2048, 0, 2);
      this._sampleCursor = 0;
      proc.onaudioprocess = (ev) => {
        if (!this.running || !this._frameProvider) return;
        const outL = ev.outputBuffer.getChannelData(0);
        const outR = ev.outputBuffer.getChannelData(1);
        const { frame, secInMin } = this._frameProvider();
        synthesizeBlockJS(outL, {
          sampleRate: this.ctx.sampleRate,
          startSecInMin: secInMin,
          phaseOriginSec: this._sampleCursor / this.ctx.sampleRate,
          amDrops: frame.amDrops,
          pmBits: frame.pm,
          ...this.cfg,
        });
        outR.set(outL);
        this._sampleCursor += outL.length;
      };
      proc.connect(this.ctx.destination);
      this.node = proc;
      this.running = true;
    }
    return this.ctx.sampleRate;
  }

  updateConfig(cfg) {
    Object.assign(this.cfg, cfg);
    if (this.running && this.node?.port) {
      this.node.port.postMessage({ cfg: this.cfg });
    }
  }

  syncFrame() {
    if (!this.running || !this._frameProvider || !this.node?.port || !this.ctx) return;
    const { frame, secInMin } = this._frameProvider();
    this.node.port.postMessage({
      cfg: this.cfg,
      amDrops: frame.amDrops,
      pmBits: frame.pm,
      prevMinLastPm: 0,
      anchorSecInMin: secInMin,
      anchorCtxTime: this.ctx.currentTime,
    });
  }

  stop() {
    this.running = false;
    if (this.node) {
      try { this.node.disconnect(); } catch (_) {}
      this.node = null;
    }
    if (this.ctx) {
      try { this.ctx.close(); } catch (_) {}
      this.ctx = null;
    }
  }
}
