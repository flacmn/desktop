// A live oscilloscope of an <audio> element. Each element is routed through Web Audio once, from a click, the first
// time it needs a scope (it then plays through that graph for good: a media element can only be wired up once).
// A channel splitter feeds one analyser per channel, and each Scope draws the samples of its own element.
// Two views:
//   wave  about 20 ms of the left channel, triggered on a rising zero crossing so the trace holds still
//   xy    a stereo figure that keeps its shape open: x is the mid (L+R) a quarter-cycle later plus some of the side
//         (L-R), y is the mid now; the delay follows the dominant pitch, so a tone draws a loop and chords draw
//         rosettes. One automatic gain scales both axes, so the figure keeps its real shape (a wide stereo moment
//         looks wide, a narrow one narrow); the radius is put on a log curve (LOG_K, same angle), which opens up the
//         quiet middle where most music sits; the older part of the trace fades like phosphor, and the last GLOW_MS
//         of frames stay on screen, fading, behind the newest. Log 6 and 100 ms, as on the Pi library player.
// Nothing clips: the wave's gain backs off at once on loud passages (recovering slowly), and the XY figure is never
// drawn past this frame's fit. The trace can take an album's colour (Scope.colour), as on the Pi library player.

import { audioContext } from "./engine.js";

let ctx = null;
const LOG_K = 0.1,
  GLOW_MS = 100; // as on the deck
// The noise floor: below FLOOR_DB (the mid's RMS, dBFS) the figure fades out, coming back HYST_DB above it, so hiss
// isn't blown up by the auto gain. Shared defaults with the deck.
const FLOOR_DB = -78,
  HYST_DB = 3,
  GATE_OPEN = 0.5,
  GATE_CLOSE = 0.1;
function gateStep(st, l, r) {
  let ss = 0;
  for (let i = 0; i < l.length; i++) {
    const m = (l[i] + r[i]) / 2;
    ss += m * m;
  }
  const db = 20 * Math.log10(Math.max(Math.sqrt(ss / Math.max(1, l.length)), 1e-7));
  if (st.open && db < FLOOR_DB) st.open = false;
  else if (!st.open && db >= FLOOR_DB + HYST_DB) st.open = true;
  st.level += ((st.open ? 1 : 0) - st.level) * (st.open ? GATE_OPEN : GATE_CLOSE);
  return st.level;
}

const taps = new Map(); // audio element -> its two analysers

// Call from a click (browsers only start audio from a user gesture). `audioEl` is an <audio> element, or the player's
// engine (engine.js), which says where to listen with tapPoint().
export function wireAudio(audioEl) {
  if (!ctx) ctx = audioContext();
  if (!ctx) return false;
  const tap = taps.get(audioEl);
  const point = audioEl.tapPoint ? audioEl.tapPoint() : null;
  if (!tap || (point && tap.point !== point)) {
    // the engine's tap point changed: listen there
    let src = point;
    if (!src) {
      src = ctx.createMediaElementSource(audioEl);
      src.connect(ctx.destination);
    }
    const split = ctx.createChannelSplitter(2);
    const l = ctx.createAnalyser(),
      r = ctx.createAnalyser();
    l.fftSize = r.fftSize = 2048;
    src.connect(split);
    split.connect(l, 0);
    split.connect(r, 1);
    taps.set(audioEl, { l, r, point });
  }
  if (ctx.state === "suspended") ctx.resume();
  return true;
}

export function resumeAudio() {
  if (ctx && ctx.state === "suspended") ctx.resume();
}

export class Scope {
  constructor(canvas, audioEl) {
    this.canvas = canvas;
    this.audio = audioEl;
    this.mode = "wave";
    this.gs = 0;
    this.gw = 1.6;
    this.glow = [];
    this.glowAt = -1;
    this.colour = ""; // "" for the theme's primary colour
    this.l = new Float32Array(2048);
    this.r = new Float32Array(2048);
    this.running = false;
    this.frame = this.frame.bind(this);
  }

  start() {
    if (!this.running) {
      this.running = true;
      requestAnimationFrame(this.frame);
    }
  }
  stop() {
    this.running = false;
  }

  frame() {
    if (!this.running || !this.canvas.isConnected) {
      this.running = false;
      return;
    }
    this.draw();
    requestAnimationFrame(this.frame);
  }

  draw() {
    const c = this.canvas,
      dpr = window.devicePixelRatio || 1;
    const W = Math.round(c.clientWidth * dpr),
      H = Math.round(c.clientHeight * dpr);
    if (!W || !H) return;
    if (c.width !== W || c.height !== H) {
      c.width = W;
      c.height = H;
    }
    const x = c.getContext("2d");
    x.clearRect(0, 0, W, H);
    const l = this.l,
      r = this.r;
    const tap = taps.get(this.audio);
    if (tap) {
      tap.l.getFloatTimeDomainData(l);
      tap.r.getFloatTimeDomainData(r);
    } else {
      l.fill(0);
      r.fill(0);
    }
    const css = getComputedStyle(document.documentElement);
    x.strokeStyle = this.colour || css.getPropertyValue("--primary").trim() || "#2E2E33";
    x.lineJoin = "round";
    x.lineCap = "round";
    if (this.mode === "xy") this.drawXY(x, W, H, dpr);
    else this.drawWave(x, W, H, dpr);
  }

  drawWave(x, W, H, dpr) {
    const l = this.l,
      n = 882; // 20 ms at 44.1 kHz
    let s0 = 0;
    for (let i = 1; i < 1100; i++)
      if (l[i - 1] < 0 && l[i] >= 0) {
        s0 = i;
        break;
      }
    let peak = 1e-4;
    for (let i = 0; i <= n; i++) peak = Math.max(peak, Math.abs(l[s0 + i] || 0));
    const fit = Math.min(1.6, 0.95 / (0.9 * peak)); // never past 95% of the half-height
    this.gw = fit < this.gw ? fit : this.gw + (fit - this.gw) * 0.08;
    const pad = (x.lineWidth = 2 * dpr);
    x.beginPath();
    for (let i = 0; i <= n; i++) {
      const px = pad + (i / n) * (W - 2 * pad),
        py = H / 2 - (l[s0 + i] || 0) * (H / 2 - pad) * 0.9 * this.gw;
      i ? x.lineTo(px, py) : x.moveTo(px, py);
    }
    x.stroke();
  }

  drawXY(x, W, H, dpr) {
    const l = this.l,
      r = this.r,
      n = 500,
      STEP = 3;
    this.gate = this.gate || { open: true, level: 1 };
    const fade = gateStep(this.gate, l, r);
    let cross = 0;
    for (let i = 1; i < l.length; i++) if (l[i - 1] + r[i - 1] < 0 && l[i] + r[i] >= 0) cross++;
    const rate = ctx ? ctx.sampleRate : 44100;
    const f0 = Math.max(30, (cross * rate) / l.length),
      D = Math.max(6, Math.min(200, Math.round(rate / (4 * f0))));
    const at = (a, i) => {
      i = Math.min(a.length - 2, i);
      return (a[i] + a[i + 1]) / 2;
    };
    const xs = new Float32Array(n),
      ys = new Float32Array(n);
    let mx = 1e-4,
      my = 1e-4;
    for (let j = 0; j < n; j++) {
      const i = j * STEP,
        k = i + D,
        mid = (at(l, k) + at(r, k)) / 2,
        side = (at(l, k) - at(r, k)) / 2;
      xs[j] = mid + side * 0.25;
      ys[j] = (at(l, i) + at(r, i)) / 2 - side * 0.25;
      mx = Math.max(mx, Math.abs(xs[j]));
      my = Math.max(my, Math.abs(ys[j]));
    }
    const AX = W * 0.47,
      AY = H * 0.45; // half the box's width and height, in pixels
    const t = Math.min(40 * AY, (0.95 * AX) / mx, (0.95 * AY) / my); // one gain, in pixels: the biggest that fits
    this.gs = this.gs ? this.gs + (t - this.gs) * (t < this.gs ? 0.5 : 0.08) : t; // shrink fast on peaks, grow back slowly
    const g = Math.min(this.gs, t),
      norm = Math.asinh(LOG_K); // never past this frame's fit: no clipping
    const pts = new Float32Array(2 * n);
    for (let j = 0; j < n; j++) {
      const u = xs[j] * g,
        v = ys[j] * g,
        rad = Math.hypot(u / AX, v / AY); // rad within 0.95
      const s = rad > 0 ? ((Math.asinh((LOG_K * rad) / 0.95) / norm) * 0.95) / rad : 1; // log radius, same angle
      pts[2 * j] = W / 2 + u * s;
      pts[2 * j + 1] = H / 2 - v * s;
    }
    const now = performance.now(); // afterglow: frames kept at 30 a second
    if (now - this.glowAt >= 33 || !this.glow.length) {
      this.glow.push({ t: now, pts });
      this.glowAt = now;
    } else this.glow[this.glow.length - 1] = { t: this.glow[this.glow.length - 1].t, pts };
    this.glow = this.glow.filter((f, i) => i === this.glow.length - 1 || now - f.t < GLOW_MS);
    const parts = 16,
      per = Math.ceil(n / parts);
    x.lineWidth = 2.5 * dpr;
    for (const f of this.glow) {
      const mul = fade * (f === this.glow[this.glow.length - 1] ? 1 : 0.5 * Math.exp(-(now - f.t) / (GLOW_MS / 4.9)));
      for (let p = 0; p < parts; p++) {
        x.globalAlpha = mul * (0.4 + 0.6 * ((p + 1) / parts) ** 1.6);
        x.beginPath();
        for (let i = p * per; i <= Math.min(n - 1, (p + 1) * per); i++)
          i === p * per ? x.moveTo(f.pts[2 * i], f.pts[2 * i + 1]) : x.lineTo(f.pts[2 * i], f.pts[2 * i + 1]);
        x.stroke();
      }
    }
    x.globalAlpha = 1;
  }
}

/** The small live scope beside the song playing and beside its album's title, as on the phone (flacmn-mobile,
 * scope_view.dart, calm): the XY figure's shape, a 1 px line in one solid colour, no afterglow; a new figure 20 times
 * a second, the line easing half way towards it each frame. Paused, a solid dot. `audioOf` gives the element playing
 * now (the player swaps two). It stops by itself once its canvas leaves the page. */
const stillMotion = typeof matchMedia === "function" ? matchMedia("(prefers-reduced-motion: reduce)") : null;
export class MiniScope {
  constructor(canvas, audioOf, colour) {
    this.canvas = canvas;
    this.audioOf = audioOf;
    this.colour = colour;
    this.l = new Float32Array(2048);
    this.r = new Float32Array(2048);
    this.cur = null;
    this.target = null;
    this.at = 0;
    this.gs = 0;
    this.frame = this.frame.bind(this);
    requestAnimationFrame(this.frame);
  }

  frame(now) {
    if (!this.canvas.isConnected) return;
    this.draw(now);
    requestAnimationFrame(this.frame);
  }

  draw(now) {
    const c = this.canvas,
      dpr = window.devicePixelRatio || 1;
    const W = Math.round(c.clientWidth * dpr),
      H = Math.round(c.clientHeight * dpr);
    if (!W || !H) return;
    if (c.width !== W || c.height !== H) {
      c.width = W;
      c.height = H;
    }
    const x = c.getContext("2d");
    x.clearRect(0, 0, W, H);
    x.fillStyle = x.strokeStyle = this.colour;
    const el = this.audioOf(),
      tap = el && taps.get(el);
    // paused: a dot (9 pt on the phone); under Reduce motion the dot too, playing or not (the row's bold and
    // aria-current still say which song plays)
    if (!el || el.paused || !tap || stillMotion?.matches) {
      x.beginPath();
      x.arc(W / 2, H / 2, 4.5 * dpr * (W / (20 * dpr)), 0, 2 * Math.PI);
      x.fill();
      this.cur = null;
      return;
    }
    if (!this.target || now - this.at >= 50) {
      this.target = this.figure(tap, W, H);
      this.at = now;
    }
    if (!this.cur) this.cur = Float32Array.from(this.target);
    for (let i = 0; i < this.cur.length; i++) this.cur[i] += (this.target[i] - this.cur[i]) * 0.5;
    x.lineWidth = dpr;
    x.lineJoin = "round";
    x.lineCap = "round";
    x.beginPath();
    for (let i = 0; i < this.cur.length; i += 2)
      i ? x.lineTo(this.cur[i], this.cur[i + 1]) : x.moveTo(this.cur[i], this.cur[i + 1]);
    x.stroke();
  }

  // the big scope's XY figure (Scope.drawXY): the mid a quarter-cycle later against the mid now, one gain, a log radius
  figure(tap, W, H) {
    const l = this.l,
      r = this.r,
      n = 180,
      STEP = 6;
    tap.l.getFloatTimeDomainData(l);
    tap.r.getFloatTimeDomainData(r);
    let cross = 0;
    for (let i = 1; i < l.length; i++) if (l[i - 1] + r[i - 1] < 0 && l[i] + r[i] >= 0) cross++;
    const rate = ctx ? ctx.sampleRate : 44100;
    const f0 = Math.max(30, (cross * rate) / l.length),
      D = Math.max(6, Math.min(200, Math.round(rate / (4 * f0))));
    const at = (a, i) => a[Math.min(a.length - 1, i)];
    const xs = new Float32Array(n),
      ys = new Float32Array(n);
    let mx = 1e-4,
      my = 1e-4;
    for (let j = 0; j < n; j++) {
      const i = j * STEP,
        k = i + D,
        mid = (at(l, k) + at(r, k)) / 2,
        side = (at(l, k) - at(r, k)) / 2;
      xs[j] = mid + side * 0.9;
      ys[j] = (at(l, i) + at(r, i)) / 2 - side * 0.5;
      mx = Math.max(mx, Math.abs(xs[j]));
      my = Math.max(my, Math.abs(ys[j]));
    }
    const AX = W * 0.45,
      AY = H * 0.45;
    const t = Math.min(40 * AY, (0.95 * AX) / mx, (0.95 * AY) / my);
    this.gs = this.gs ? this.gs + (t - this.gs) * (t < this.gs ? 0.5 : 0.08) : t;
    const g = Math.min(this.gs, t),
      norm = Math.asinh(LOG_K),
      pts = new Float32Array(2 * n);
    for (let j = 0; j < n; j++) {
      const u = xs[j] * g,
        v = ys[j] * g,
        rad = Math.hypot(u / AX, v / AY);
      const s = rad > 0 ? ((Math.asinh((LOG_K * rad) / 0.95) / norm) * 0.95) / rad : 1;
      pts[2 * j] = W / 2 + u * s;
      pts[2 * j + 1] = H / 2 - v * s;
    }
    return pts;
  }
}
