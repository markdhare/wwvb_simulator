/**
 * NIST WWVB SP 432 (AM/PWM) + Enhanced Rev 1.13 (BPSK + Hamming(31,26))
 * Pure ES module — bit-exact match with Python wwvb_simulator.wwvb.encoder & decoder.
 */

export const WWVB_PM_EPOCH_MS = Date.UTC(2000, 0, 1, 0, 0, 0, 0);
export const SYNC_T_BITS = [0, 0, 1, 1, 1, 0, 1, 1, 0, 1, 0, 0, 0];
export const PM_TRANSITION_OFFSET_S = 0.1;

export const PARITY_TAPS = [
  [23, 21, 20, 17, 16, 15, 14, 13, 9, 8, 6, 5, 4, 2, 0],
  [24, 22, 21, 18, 17, 16, 15, 14, 10, 9, 7, 6, 5, 3, 1],
  [25, 23, 22, 19, 18, 17, 16, 15, 11, 10, 8, 7, 6, 4, 2],
  [24, 21, 19, 18, 15, 14, 13, 12, 11, 7, 6, 4, 3, 2, 0],
  [25, 22, 20, 19, 16, 15, 14, 13, 12, 8, 7, 5, 4, 3, 1],
];

export const DST_CODES = {
  NOT_IN_EFFECT: { bit57: 0, bit58: 0, code: "00", label: "STD (DST Off)" },
  BEGINS_TODAY:  { bit57: 1, bit58: 0, code: "10", label: "DST Begins" },
  IN_EFFECT:     { bit57: 1, bit58: 1, code: "11", label: "DST Active" },
  ENDS_TODAY:    { bit57: 0, bit58: 1, code: "01", label: "DST Ends" },
};

// NIST Table 4: key = `${dstKey}:${lsDelta}` where lsDelta in {0, 1, -1}
export const DST_LS_TABLE = {
  "NOT_IN_EFFECT:0":  [0, 1, 0, 0, 0],
  "NOT_IN_EFFECT:1":  [1, 1, 0, 0, 1],
  "NOT_IN_EFFECT:-1": [0, 0, 1, 0, 0],
  "BEGINS_TODAY:0":   [1, 0, 1, 1, 0],
  "BEGINS_TODAY:1":   [1, 1, 0, 1, 0],
  "BEGINS_TODAY:-1":  [1, 0, 0, 0, 0],
  "IN_EFFECT:0":      [0, 0, 0, 1, 1],
  "IN_EFFECT:1":      [1, 1, 1, 1, 1],
  "IN_EFFECT:-1":     [0, 1, 1, 0, 1],
  "ENDS_TODAY:0":     [1, 0, 1, 0, 1],
  "ENDS_TODAY:1":     [1, 1, 1, 0, 0],
  "ENDS_TODAY:-1":    [0, 1, 1, 1, 0],
};

export const DST_NEXT_US_STANDARD = [0, 1, 1, 0, 1, 1];

const EXTENDED_FTW = Array.from(
  "1101000111010110010110011011100011000010110100111010010101000010111000101101011011011111111000000100100100",
  (c) => Number(c)
);
const _LFSR_127 = Array.from(
  "1111111001101101010100010010011001111000111011101011110100101100101001110010001100010111000010000110100000111110110000001010110",
  (c) => Number(c)
);
const EXTENDED_LFSR_254 = _LFSR_127.concat(_LFSR_127);

// Precompute Hamming(31, 26) syndrome lookup map
const HAMMING_SYNDROME_MAP = new Map();
for (let p = 0; p < 5; p++) {
  HAMMING_SYNDROME_MAP.set(1 << p, { kind: "parity", idx: p });
}
for (let d = 0; d < 26; d++) {
  let syn = 0;
  for (let p = 0; p < 5; p++) {
    if (PARITY_TAPS[p].includes(d)) syn |= 1 << p;
  }
  HAMMING_SYNDROME_MAP.set(syn, { kind: "data", idx: d });
}

export function isLeapYear(year) {
  return (year % 4 === 0 && year % 100 !== 0) || year % 400 === 0;
}

export function dayOfYearUTC(date) {
  const start = Date.UTC(date.getUTCFullYear(), 0, 1);
  const cur = Date.UTC(date.getUTCFullYear(), date.getUTCMonth(), date.getUTCDate());
  return Math.floor((cur - start) / 86400000) + 1;
}

function nthSundayUTC(year, month0, n) {
  const firstDow = new Date(Date.UTC(year, month0, 1)).getUTCDay(); // 0=Sun
  const day = 1 + ((7 - firstDow) % 7) + 7 * (n - 1);
  return Date.UTC(year, month0, day);
}

export function usDstKeyForUTC(date) {
  const y = date.getUTCFullYear();
  const today = Date.UTC(y, date.getUTCMonth(), date.getUTCDate());
  const spring = nthSundayUTC(y, 2, 2); // 2nd Sun Mar
  const fall = nthSundayUTC(y, 10, 1);   // 1st Sun Nov
  if (today === spring) return "BEGINS_TODAY";
  if (today === fall) return "ENDS_TODAY";
  if (today > spring && today < fall) return "IN_EFFECT";
  return "NOT_IN_EFFECT";
}

export function computeHammingParity(timeMin26) {
  return PARITY_TAPS.map((taps) => {
    let acc = 0;
    for (const idx of taps) acc ^= (timeMin26 >>> idx) & 1;
    return acc;
  });
}

function bcdBit(value, weight) {
  let digit, bw;
  if (weight >= 100) {
    digit = Math.floor(value / 100) % 10;
    bw = weight / 100;
  } else if (weight >= 10) {
    digit = Math.floor(value / 10) % 10;
    bw = weight / 10;
  } else {
    digit = value % 10;
    bw = weight;
  }
  return (digit & bw) ? 1 : 0;
}

export function encodeWWVBFrame(dateUTC, options = {}) {
  const {
    dut1Tenths = 0,
    dstKey = null,
    leapSecond = 0,
    allowExtendedPM = true,
  } = options;

  const minMs = Math.floor(dateUTC.getTime() / 60000) * 60000;
  const d = new Date(minMs);
  const year = d.getUTCFullYear();
  const year2 = year % 100;
  const doy = dayOfYearUTC(d);
  const hour = d.getUTCHours();
  const minute = d.getUTCMinutes();
  const leapYear = isLeapYear(year);
  const resolvedDstKey = dstKey || usDstKeyForUTC(d);
  const dst = DST_CODES[resolvedDstKey] || DST_CODES.NOT_IN_EFFECT;
  const dut1 = Math.max(-9, Math.min(9, Math.round(dut1Tenths)));
  const dut1Mag = Math.abs(dut1);
  const dut1Pos = dut1 >= 0 ? 1 : 0;
  const dut1Neg = dut1 < 0 ? 1 : 0;
  const lswAm = leapSecond !== 0 ? 1 : 0;

  const am = new Array(60);
  const amMeta = new Array(60);
  const setAM = (s, sym, label, field) => {
    am[s] = sym;
    amMeta[s] = { label, field };
  };
  const bSym = (v) => (v ? "1" : "0");

  setAM(0, "M", "FRM", "MARKER");
  setAM(1, bSym(bcdBit(minute, 40)), "M40", "MINUTE");
  setAM(2, bSym(bcdBit(minute, 20)), "M20", "MINUTE");
  setAM(3, bSym(bcdBit(minute, 10)), "M10", "MINUTE");
  setAM(4, "0", "0", "UNUSED");
  setAM(5, bSym(bcdBit(minute, 8)), "M8", "MINUTE");
  setAM(6, bSym(bcdBit(minute, 4)), "M4", "MINUTE");
  setAM(7, bSym(bcdBit(minute, 2)), "M2", "MINUTE");
  setAM(8, bSym(bcdBit(minute, 1)), "M1", "MINUTE");
  setAM(9, "M", "P1", "MARKER");
  setAM(10, "0", "0", "UNUSED");
  setAM(11, "0", "0", "UNUSED");
  setAM(12, bSym(bcdBit(hour, 20)), "H20", "HOUR");
  setAM(13, bSym(bcdBit(hour, 10)), "H10", "HOUR");
  setAM(14, "0", "0", "UNUSED");
  setAM(15, bSym(bcdBit(hour, 8)), "H8", "HOUR");
  setAM(16, bSym(bcdBit(hour, 4)), "H4", "HOUR");
  setAM(17, bSym(bcdBit(hour, 2)), "H2", "HOUR");
  setAM(18, bSym(bcdBit(hour, 1)), "H1", "HOUR");
  setAM(19, "M", "P2", "MARKER");
  setAM(20, "0", "0", "UNUSED");
  setAM(21, "0", "0", "UNUSED");
  setAM(22, bSym(bcdBit(doy, 200)), "D200", "DOY");
  setAM(23, bSym(bcdBit(doy, 100)), "D100", "DOY");
  setAM(24, "0", "0", "UNUSED");
  setAM(25, bSym(bcdBit(doy, 80)), "D80", "DOY");
  setAM(26, bSym(bcdBit(doy, 40)), "D40", "DOY");
  setAM(27, bSym(bcdBit(doy, 20)), "D20", "DOY");
  setAM(28, bSym(bcdBit(doy, 10)), "D10", "DOY");
  setAM(29, "M", "P3", "MARKER");
  setAM(30, bSym(bcdBit(doy, 8)), "D8", "DOY");
  setAM(31, bSym(bcdBit(doy, 4)), "D4", "DOY");
  setAM(32, bSym(bcdBit(doy, 2)), "D2", "DOY");
  setAM(33, bSym(bcdBit(doy, 1)), "D1", "DOY");
  setAM(34, "0", "0", "UNUSED");
  setAM(35, "0", "0", "UNUSED");
  setAM(36, bSym(dut1Pos), "UT+", "DUT1");
  setAM(37, bSym(dut1Neg), "UT-", "DUT1");
  setAM(38, bSym(dut1Pos), "UT+", "DUT1");
  setAM(39, "M", "P4", "MARKER");
  setAM(40, bSym(bcdBit(dut1Mag, 8)), "U.8", "DUT1");
  setAM(41, bSym(bcdBit(dut1Mag, 4)), "U.4", "DUT1");
  setAM(42, bSym(bcdBit(dut1Mag, 2)), "U.2", "DUT1");
  setAM(43, bSym(bcdBit(dut1Mag, 1)), "U.1", "DUT1");
  setAM(44, "0", "0", "UNUSED");
  setAM(45, bSym(bcdBit(year2, 80)), "Y80", "YEAR");
  setAM(46, bSym(bcdBit(year2, 40)), "Y40", "YEAR");
  setAM(47, bSym(bcdBit(year2, 20)), "Y20", "YEAR");
  setAM(48, bSym(bcdBit(year2, 10)), "Y10", "YEAR");
  setAM(49, "M", "P5", "MARKER");
  setAM(50, bSym(bcdBit(year2, 8)), "Y8", "YEAR");
  setAM(51, bSym(bcdBit(year2, 4)), "Y4", "YEAR");
  setAM(52, bSym(bcdBit(year2, 2)), "Y2", "YEAR");
  setAM(53, bSym(bcdBit(year2, 1)), "Y1", "YEAR");
  setAM(54, "0", "0", "UNUSED");
  setAM(55, bSym(leapYear ? 1 : 0), "LYI", "FLAGS");
  setAM(56, bSym(lswAm), "LSW", "FLAGS");
  setAM(57, bSym(dst.bit57), "DST1", "DST");
  setAM(58, bSym(dst.bit58), "DST0", "DST");
  setAM(59, "M", "P0", "MARKER");

  // Enhanced PM (BPSK)
  const elapsedMin = Math.floor((minMs - WWVB_PM_EPOCH_MS) / 60000);
  const timeMin26 = elapsedMin & 0x3ffffff;
  const timePar5 = computeHammingParity(timeMin26);
  const dstLs5 = DST_LS_TABLE[`${resolvedDstKey}:${leapSecond}`] || DST_LS_TABLE["NOT_IN_EFFECT:0"];

  const inExt = (minute >= 10 && minute < 16) || (minute >= 40 && minute < 46);
  const pmExtended = allowExtendedPM && inExt;
  const pm = new Array(60);
  const pmMeta = new Array(60);
  const setPM = (s, bit, label, field) => {
    pm[s] = bit;
    pmMeta[s] = { label, field };
  };

  if (pmExtended) {
    const minno = minute % 10;
    const dstCode = (dst.bit57 << 1) | dst.bit58;
    let seqno = Math.floor(minute / 30) * 2;
    if (dstCode === 3) seqno += 1;
    else if (dstCode === 2) {
      if (hour >= 4 && hour < 11) seqno += 90;
      else if (hour >= 11) seqno += 1;
    } else if (dstCode === 1) {
      if (hour < 4) seqno += 1;
      else if (hour < 11) seqno += 91;
    }
    const infoSeq = EXTENDED_LFSR_254.slice(seqno, seqno + 127);
    const revSeq = infoSeq.slice().reverse();
    const fullSeq = infoSeq.concat(EXTENDED_FTW, revSeq);
    const base = minno * 60;
    for (let s = 0; s < 60; s++) {
      const g = base + s;
      if (g < 127) setPM(s, fullSeq[g], `L${g}`, "EXT_LFSR");
      else if (g < 233) setPM(s, fullSeq[g], `F${g - 127}`, "EXT_FTW");
      else setPM(s, fullSeq[g], `R${g - 233}`, "EXT_LFSR");
    }
  } else {
    const tbit = (i) => (timeMin26 >>> i) & 1;
    for (let s = 0; s < 13; s++) setPM(s, SYNC_T_BITS[s], `S${s}`, "SYNC");
    [4, 3, 2, 1, 0].forEach((p, idx) => setPM(13 + idx, timePar5[p], `P${p}`, "PARITY"));
    setPM(18, tbit(25), "T25", "TIME");
    setPM(19, tbit(0), "T0*", "TIME");
    for (let i = 0; i < 9; i++) setPM(20 + i, tbit(24 - i), `T${24 - i}`, "TIME");
    setPM(29, 0, "R0", "RESERVED");
    for (let i = 0; i < 9; i++) setPM(30 + i, tbit(15 - i), `T${15 - i}`, "TIME");
    setPM(39, 1, "R1", "RESERVED");
    for (let i = 0; i < 7; i++) setPM(40 + i, tbit(6 - i), `T${6 - i}`, "TIME");
    const dlPos = [[47, 4], [48, 3], [50, 2], [51, 1], [52, 0]];
    dlPos.forEach(([sec, dIdx]) => setPM(sec, dstLs5[4 - dIdx], `DL${dIdx}`, "DST_LS"));
    setPM(49, 1, "N", "NOTICE");
    for (let i = 0; i < 6; i++) setPM(53 + i, DST_NEXT_US_STANDARD[i], `DN${5 - i}`, "DST_NEXT");
    setPM(59, 0, "S-1", "SYNC");
  }

  const amDrops = am.map((sym) => (sym === "M" ? 0.8 : sym === "1" ? 0.5 : 0.2));

  return {
    minuteMs: minMs,
    dateUTC: d,
    doy,
    year,
    leapYear,
    dut1Tenths: dut1,
    dstKey: resolvedDstKey,
    dstLabel: dst.label,
    timeMin26,
    timePar5,
    dstLs5,
    pmExtended,
    am,
    amDrops,
    amMeta,
    pm,
    pmMeta,
  };
}

// =========================================================================
// Decoders (AM SP 432 + Enhanced PM BPSK with Hamming(31,26) ECC)
// =========================================================================

function decodeBcd(bits, weights) {
  let h = 0, t = 0, o = 0;
  for (let i = 0; i < bits.length; i++) {
    const b = bits[i];
    if (b !== 0 && b !== 1) return null;
    const w = weights[i];
    if (w >= 100) h += b * (w / 100);
    else if (w >= 10) t += b * (w / 10);
    else o += b * w;
  }
  if (h > 9 || t > 9 || o > 9) return null;
  return h * 100 + t * 10 + o;
}

export function decodeAMFrame(symbols) {
  if (symbols.length !== 60) return null;
  const markers = [0, 9, 19, 29, 39, 49, 59];
  const markerHits = markers.reduce((a, i) => a + (symbols[i] === "M" ? 1 : 0), 0);
  if (markerHits < 6) return null;

  const unused = [4, 10, 11, 14, 20, 21, 24, 34, 35, 44, 54];
  const unusedHits = unused.reduce((a, i) => a + (symbols[i] === "0" ? 1 : 0), 0);
  if (unusedHits < 9) return null;

  const bitAt = (p) => (symbols[p] === "0" ? 0 : symbols[p] === "1" ? 1 : null);
  const readF = (pos, w) => {
    const arr = pos.map(bitAt);
    if (arr.some((v) => v === null)) return null;
    return decodeBcd(arr, w);
  };

  const minute = readF([1, 2, 3, 5, 6, 7, 8], [40, 20, 10, 8, 4, 2, 1]);
  const hour = readF([12, 13, 15, 16, 17, 18], [20, 10, 8, 4, 2, 1]);
  const doy = readF([22, 23, 25, 26, 27, 28, 30, 31, 32, 33], [200, 100, 80, 40, 20, 10, 8, 4, 2, 1]);
  const dut1Mag = readF([40, 41, 42, 43], [8, 4, 2, 1]);
  const year2 = readF([45, 46, 47, 48, 50, 51, 52, 53], [80, 40, 20, 10, 8, 4, 2, 1]);
  if ([minute, hour, doy, dut1Mag, year2].some((v) => v === null)) return null;
  if (minute > 59 || hour > 23 || doy < 1 || doy > 366 || dut1Mag > 9) return null;

  const year = 2000 + year2;
  const ly = isLeapYear(year);
  if (doy === 366 && !ly) return null;

  const lyBit = bitAt(55), lswBit = bitAt(56), dst1 = bitAt(57), dst0 = bitAt(58);
  const s36 = bitAt(36), s37 = bitAt(37), s38 = bitAt(38);
  if ([lyBit, lswBit, dst1, dst0, s36, s37, s38].some((v) => v === null)) return null;
  if (Boolean(lyBit) !== ly) return null;

  let dut1Tenths;
  if (s36 === 1 && s37 === 0 && s38 === 1) dut1Tenths = dut1Mag;
  else if (s36 === 0 && s37 === 1 && s38 === 0) dut1Tenths = -dut1Mag;
  else return null;

  const dstKey = dst1 === 0 && dst0 === 0 ? "NOT_IN_EFFECT"
    : dst1 === 1 && dst0 === 0 ? "BEGINS_TODAY"
    : dst1 === 1 && dst0 === 1 ? "IN_EFFECT" : "ENDS_TODAY";

  const minuteMs = Date.UTC(year, 0, 1, hour, minute, 0, 0) + (doy - 1) * 86400000;
  return {
    source: "AM",
    minuteMs,
    dut1Tenths,
    dstKey,
    leapYear: ly,
    quality: (markerHits / 7) * 0.6 + (unusedHits / 11) * 0.4,
    eccCorrected: 0,
    pmInverted: false,
  };
}

function decodePMWithPolarity(bits, inverted) {
  const b = inverted ? bits.map((x) => 1 - x) : bits;
  let syncMatches = b[59] === 0 ? 1 : 0;
  for (let i = 0; i < 13; i++) if (b[i] === SYNC_T_BITS[i]) syncMatches++;
  if (syncMatches < 13) return null;

  const rxPar = [b[17], b[16], b[15], b[14], b[13]];
  const timePos = [
    [18, 25],
    [20, 24], [21, 23], [22, 22], [23, 21], [24, 20], [25, 19], [26, 18], [27, 17], [28, 16],
    [30, 15], [31, 14], [32, 13], [33, 12], [34, 11], [35, 10], [36, 9], [37, 8], [38, 7],
    [40, 6], [41, 5], [42, 4], [43, 3], [44, 2], [45, 1], [46, 0],
  ];
  let timeMin = 0;
  for (const [sec, bitIdx] of timePos) {
    if (b[sec]) timeMin |= 1 << bitIdx;
  }

  const calcPar = computeHammingParity(timeMin);
  let syndrome = 0;
  for (let p = 0; p < 5; p++) {
    if (rxPar[p] !== calcPar[p]) syndrome |= 1 << p;
  }

  let eccCorrected = 0;
  if (syndrome !== 0) {
    const fix = HAMMING_SYNDROME_MAP.get(syndrome);
    if (!fix) return null;
    if (fix.kind === "data") timeMin ^= 1 << fix.idx;
    eccCorrected = 1;
    if (fix.kind === "data") {
      const recheck = computeHammingParity(timeMin);
      for (let p = 0; p < 5; p++) if (recheck[p] !== rxPar[p]) return null;
    }
  }
  if (timeMin > 53000000) return null;

  const structHits =
    (b[19] === (timeMin & 1) ? 1 : 0) +
    (b[29] === 0 ? 1 : 0) +
    (b[39] === 1 ? 1 : 0);
  if (structHits < 2) return null;

  const dl = [b[47], b[48], b[50], b[51], b[52]];
  let bestDist = 99;
  let bestDstKey = "NOT_IN_EFFECT";
  for (const [key, code] of Object.entries(DST_LS_TABLE)) {
    let dist = 0;
    for (let i = 0; i < 5; i++) if (code[i] !== dl[i]) dist++;
    if (dist < bestDist) {
      bestDist = dist;
      bestDstKey = key.split(":")[0];
    }
  }
  if (bestDist > 1) return null;

  const minuteMs = WWVB_PM_EPOCH_MS + timeMin * 60000;
  return {
    source: "PM",
    minuteMs,
    dut1Tenths: null,
    dstKey: bestDstKey,
    leapYear: isLeapYear(new Date(minuteMs).getUTCFullYear()),
    quality: (syncMatches / 14) * 0.5 + (structHits / 3) * 0.25 + (eccCorrected === 0 && bestDist === 0 ? 0.25 : 0.15),
    eccCorrected,
    pmInverted: inverted,
  };
}

export function decodePMFrame(bits) {
  if (bits.length !== 60) return null;
  const norm = decodePMWithPolarity(bits, false);
  const inv = decodePMWithPolarity(bits, true);
  if (norm && inv) return norm.quality >= inv.quality ? norm : inv;
  return norm || inv;
}

export class WWVBStreamDecoder {
  constructor(mode = "am_pm") {
    this.mode = mode;
    this.reset();
  }

  setMode(mode) {
    this.mode = mode;
  }

  reset() {
    this.history = [];
    this.minuteStartSeq = null;
    this.totalSecs = 0;
    this.pmInverted = false;
    this.state = {
      locked: false,
      amLocked: false,
      pmLocked: false,
      sourcesAgree: false,
      frameAligned: false,
      currentSecond: null,
      lastDecodedMinuteMs: null,
      anchorTrueMs: 0,
      anchorPerfMs: 0,
      clockOffsetMs: 0,
      dut1Tenths: 0,
      dstKey: "NOT_IN_EFFECT",
      eccCorrected: 0,
      decodedCount: 0,
      amBits: new Array(60).fill("."),
      pmBits: new Array(60).fill("."),
      statusText: "WAITING FOR CARRIER",
    };
  }

  pushSecond(sec) {
    this.history.push(sec);
    if (this.history.length > 130) this.history.shift();
    const curSeq = this.totalSecs++;
    const hist = this.history;
    const n = hist.length;
    const mode = this.mode;

    if ((mode === "am_pm" || mode === "am") && n >= 2) {
      if (hist[n - 2].amSymbol === "M" && hist[n - 1].amSymbol === "M") {
        this.minuteStartSeq = curSeq;
      }
    }

    if ((mode === "am_pm" || mode === "pm") && n >= 14) {
      const target14 = [0, ...SYNC_T_BITS];
      let mNorm = 0, mInv = 0;
      for (let i = 0; i < 14; i++) {
        const bit = hist[n - 14 + i].pmBit;
        if (bit === target14[i]) mNorm++;
        if (1 - bit === target14[i]) mInv++;
      }
      if (mNorm >= 13) {
        this.pmInverted = false;
        this.minuteStartSeq = curSeq - 12;
      } else if (mInv >= 13) {
        this.pmInverted = true;
        this.minuteStartSeq = curSeq - 12;
      }
    }

    let amRes = null;
    let pmRes = null;
    if (n >= 60) {
      const win = hist.slice(n - 60);
      if (mode === "am_pm" || mode === "am") amRes = decodeAMFrame(win.map((h) => h.amSymbol));
      if (mode === "am_pm" || mode === "pm") {
        pmRes = decodePMFrame(win.map((h) => h.pmBit));
        if (pmRes) this.pmInverted = pmRes.pmInverted;
      }
    }

    const prev = this.state;
    if (amRes || pmRes) {
      const agree = Boolean(amRes && pmRes && amRes.minuteMs === pmRes.minuteMs);
      const chosen = pmRes && pmRes.eccCorrected === 0 ? pmRes : amRes || pmRes;
      // Completing second :59 means exact UTC right now is decodedMinute + 60,000 ms
      const trueNowMs = chosen.minuteMs + 60000;
      const offsetMs = trueNowMs - sec.endDateMs;
      this.minuteStartSeq = curSeq + 1;

      const tags = [];
      if (amRes) tags.push("AM");
      if (pmRes) tags.push(pmRes.eccCorrected ? "PM(1b ECC)" : "PM");
      const statusText = `LOCKED (${tags.join("+")})${agree ? " — VERIFIED" : ""}`;

      const tail60 = hist.slice(n - 60);
      this.state = {
        locked: true,
        amLocked: Boolean(amRes) || prev.amLocked,
        pmLocked: Boolean(pmRes) || prev.pmLocked,
        sourcesAgree: agree,
        frameAligned: true,
        currentSecond: 59,
        lastDecodedMinuteMs: chosen.minuteMs,
        anchorTrueMs: trueNowMs,
        anchorPerfMs: sec.endPerfMs,
        clockOffsetMs: offsetMs,
        dut1Tenths: amRes ? amRes.dut1Tenths : prev.dut1Tenths,
        dstKey: chosen.dstKey || prev.dstKey,
        eccCorrected: pmRes ? pmRes.eccCorrected : 0,
        decodedCount: prev.decodedCount + 1,
        amBits: tail60.map((h) => h.amSymbol),
        pmBits: tail60.map((h) => String(this.pmInverted ? 1 - h.pmBit : h.pmBit)),
        statusText,
      };
      return this.state;
    }

    const amRibbon = new Array(60).fill(".");
    const pmRibbon = new Array(60).fill(".");
    if (this.minuteStartSeq !== null) {
      let off = curSeq - this.minuteStartSeq;
      if (off >= 60) {
        this.minuteStartSeq += 60 * Math.floor(off / 60);
        off = curSeq - this.minuteStartSeq;
      }
      const alignedSec = ((off % 60) + 60) % 60;
      const startIdx = n - 1 - alignedSec;
      for (let s = 0; s <= alignedSec; s++) {
        const hi = startIdx + s;
        if (hi >= 0 && hi < n) {
          amRibbon[s] = hist[hi].amSymbol;
          pmRibbon[s] = String(this.pmInverted ? 1 - hist[hi].pmBit : hist[hi].pmBit);
        }
      }
      if (prev.locked) {
        const estTrue = prev.anchorTrueMs + (sec.endPerfMs - prev.anchorPerfMs);
        const snappedMs = Math.round(estTrue / 1000) * 1000;
        const baseStatus = prev.statusText.split("  [SEC :")[0];
        this.state = {
          ...prev,
          frameAligned: true,
          currentSecond: alignedSec,
          anchorTrueMs: snappedMs,
          anchorPerfMs: sec.endPerfMs,
          clockOffsetMs: snappedMs - sec.endDateMs,
          amBits: amRibbon,
          pmBits: pmRibbon,
          statusText: `${baseStatus}  [SEC :${String(alignedSec).padStart(2, "0")}]`,
        };
      } else {
        this.state = {
          ...prev,
          frameAligned: true,
          currentSecond: alignedSec,
          amBits: amRibbon,
          pmBits: pmRibbon,
          statusText: `MINUTE ALIGNED — RX SEC :${String(alignedSec).padStart(2, "0")}/59`,
        };
      }
    } else {
      const tail = hist.slice(Math.max(0, n - 60));
      for (let i = 0; i < tail.length; i++) {
        amRibbon[i] = tail[i].amSymbol;
        pmRibbon[i] = String(tail[i].pmBit);
      }
      this.state = {
        ...prev,
        frameAligned: false,
        currentSecond: null,
        amBits: amRibbon,
        pmBits: pmRibbon,
        statusText: `1 Hz TICK LOCKED — HUNTING :00 SYNC (${n}s rx)`,
      };
    }
    return this.state;
  }

  currentUtcMs(nowPerfMs = performance.now()) {
    if (!this.state.locked || this.state.anchorPerfMs <= 0) return null;
    return this.state.anchorTrueMs + (nowPerfMs - this.state.anchorPerfMs);
  }
}
