// The window's player (2026-12-09: "gapless playback ... on the computer"). Songs are decoded by the server
// (GET /api/audio/pcm: ffmpeg to float PCM at the window's own sample rate) and played by one AudioWorklet
// (pcm-worklet.js) from one queue of samples: the song after this one is read while this one plays and its first
// sample follows this one's last, so an album plays as it was mastered, with no gap. About 20 s are read ahead, so
// memory stays small whatever the song's length or resolution.
//
// After the worklet: the volume, then the speakers; the scope taps the sound before the volume.
//
// It has the face of an <audio> element where the rest of the page looks (paused, currentTime, duration, volume, and
// play, pause, ended, loadedmetadata and timeupdate events), and player.js gives it the song and the one after.
// A window without AudioWorklet plays through an <audio> element instead (ElementEngine): not gapless, nothing else
// changes. A silent looping <audio> element plays alongside, so the system's media keys and Now Playing still find it.

import { url } from "./api.js";

const AHEAD_S = 20;                 // seconds read ahead of what's heard
const SILENCE = "data:audio/wav;base64,UklGRiQAAABXQVZFZm10IBAAAAABAAEAQB8AAIA+AAACABAAZGF0YQAAAAA=";

let ctx = null;
/** The window's one AudioContext (the scope's too). */
export function audioContext() {
  const AC = window.AudioContext || window.webkitAudioContext;
  if (!ctx && AC) ctx = new AC({ latencyHint: "playback" });
  return ctx;
}

// ---- shared: the volume and the scope's tap after a source node -----------------------------------------------------
class Chain {
  constructor(c) {
    this.input = c.createGain();
    this.volume = c.createGain();
    this.input.connect(this.volume);
    this.volume.connect(c.destination);
  }

  /** The node the scope reads: before the volume. */
  get tapPoint() { return this.input; }
}

// ---- the gapless engine ----------------------------------------------------------------------------------------------
export class Engine extends EventTarget {
  static supported() { const c = audioContext(); return !!(c && c.audioWorklet && window.AudioWorkletNode); }

  constructor() {
    super();
    this.ctx = audioContext();
    this.chain = new Chain(this.ctx);
    this.ready = this.ctx.audioWorklet.addModule("/static/js/pcm-worklet.js").then(() => {
      this.node = new AudioWorkletNode(this.ctx, "flacmn-pcm", { numberOfInputs: 0, outputChannelCount: [2] });
      this.node.port.onmessage = (e) => this.message(e.data);
      this.node.connect(this.chain.input);
    });
    this.segs = new Map();           // seg -> {item, start, done, abort}
    this.nextSeg = 0;
    this.cur = null;                 // the segment heard (or about to be)
    this.next = null;                // the segment read after it
    this.nextItem = null;            // what player.js says comes next
    this.paused = true;
    this.pos = { seg: null, played: 0, buffered: 0, at: 0, when: 0 };
    this.waiters = [];
    this._volume = 1;
    this.keepAlive = new Audio(SILENCE);   // so the system's media controls see something playing
    this.keepAlive.loop = true;
  }

  // the face of an <audio> element
  get duration() { return this.cur ? this.segs.get(this.cur)?.item.duration || NaN : NaN; }
  get currentTime() {
    const s = this.cur && this.segs.get(this.cur);
    if (!s) return 0;
    if (this.pos.seg !== this.cur) return s.start;
    let t = s.start + this.pos.played / this.ctx.sampleRate;
    if (!this.paused) t += Math.max(0, Math.min(0.1, this.ctx.currentTime - this.pos.at));
    return Math.min(t, s.item.duration || t);
  }
  set currentTime(t) { this.seek(t); }
  get volume() { return this._volume; }
  set volume(v) { this._volume = v; this.chain.volume.gain.value = v; }
  tapPoint() { return this.chain.tapPoint; }
  emit(type) { this.dispatchEvent(new Event(type)); }

  /** Start `item` ({src: path, duration}) from `time` seconds; what was queued goes. */
  async load(item, { time = 0, paused = false } = {}) {
    await this.ready;
    for (const s of this.segs.values()) s.abort?.abort();
    this.segs.clear();
    this.node.port.postMessage({ t: "flush" });
    this.cur = this.feed(item, time);
    this.next = null;
    this.pos = { seg: null, played: 0, buffered: 0, at: 0 };
    this.setPaused(paused);
    this.emit("loadedmetadata");
    this.emit("timeupdate");
  }

  /** The song after this one ({src, duration}), or null; read once this one has all been read. */
  setNext(item) {
    const same = (a, b) => (a && b ? a.key === b.key : a === b);
    if (same(item, this.nextItem) && (this.next || !item)) return;
    this.nextItem = item;
    if (this.next) {
      this.segs.get(this.next)?.abort?.abort();
      this.segs.delete(this.next);
      this.next = null;
      this.node?.port.postMessage({ t: "cut", keep: this.cur });
    }
    this.maybeNext();
  }

  maybeNext() {
    const s = this.cur && this.segs.get(this.cur);
    if (s?.done && !this.next && this.nextItem) this.next = this.feed(this.nextItem, 0);
  }

  seek(t) {
    const s = this.cur && this.segs.get(this.cur);
    if (!s) return;
    const next = this.nextItem;
    this.nextItem = null;
    this.load(s.item, { time: Math.max(0, t), paused: this.paused }).then(() => this.setNext(next));
  }

  play() {
    this.ctx.resume();
    this.setPaused(false);
    return Promise.resolve();
  }

  pause() { this.setPaused(true); }

  setPaused(on) {
    if (this.paused === on) return;
    this.paused = on;
    this.node?.port.postMessage({ t: "pause", on });
    if (on) this.keepAlive.pause(); else this.keepAlive.play().catch(() => {});
    this.pos.at = this.ctx.currentTime;
    this.emit(on ? "pause" : "play");
  }

  stop() {
    for (const s of this.segs.values()) s.abort?.abort();
    this.segs.clear();
    this.cur = this.next = this.nextItem = null;
    this.node?.port.postMessage({ t: "flush" });
    this.setPaused(true);
  }

  // reading one song into the worklet, about AHEAD_S ahead of what's heard
  feed(item, start) {
    const seg = ++this.nextSeg, abort = new AbortController();
    const s = { item, start, done: false, abort };
    this.segs.set(seg, s);
    const rate = Math.round(this.ctx.sampleRate);
    (async () => {
      try {
        const r = await fetch(url("/audio/pcm", { path: item.src, rate, start: start.toFixed(3) }), { signal: abort.signal });
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        const reader = r.body.getReader();
        let rest = new Uint8Array(0);
        for (;;) {
          await this.room(seg);
          const { value, done } = await reader.read();
          if (done) break;
          const bytes = rest.length ? concat(rest, value) : value;
          const usable = bytes.length - (bytes.length % 8);
          if (usable) {
            const f = new Float32Array(usable / 4);
            new Uint8Array(f.buffer).set(bytes.subarray(0, usable));
            this.node.port.postMessage({ t: "data", seg, data: f }, [f.buffer]);
          }
          rest = bytes.slice(usable);
        }
        this.node.port.postMessage({ t: "end", seg });
        s.done = true;
        if (seg === this.cur) this.maybeNext();
      } catch (e) {
        if (abort.signal.aborted) return;
        if (seg === this.next) {           // the next song can't be read: dropped; tried again (and said) when it's due
          this.segs.delete(seg);
          this.next = null;
          this.node.port.postMessage({ t: "cut", keep: this.cur });
          return;
        }
        this.node.port.postMessage({ t: "end", seg });
        s.done = true;
        this.dispatchEvent(Object.assign(new Event("error"), { item, error: e, current: seg === this.cur }));
      }
    })();
    return seg;
  }

  // wait while enough is read ahead (a song after this one waits until this one is heard)
  room(seg) {
    const enough = () => !this.segs.has(seg) || this.pos.buffered < AHEAD_S * this.ctx.sampleRate;
    if (enough()) return Promise.resolve();
    return new Promise((res) => this.waiters.push({ ok: enough, res }));
  }

  message(m) {
    if (m.t === "pos") {
      this.pos = { seg: m.seg, played: m.played, buffered: m.buffered, at: m.at };
      this.waiters = this.waiters.filter((w) => (w.ok() ? (w.res(), false) : true));
      if (!this.paused && (this._tick = (this._tick || 0) + 1) % 10 === 0) this.emit("timeupdate");
    } else if (m.t === "started") {
      if (m.seg === this.next) {          // gapless: the next song's first sample, straight after this one's last
        this.segs.delete(this.cur);
        this.cur = this.next;
        this.next = null;
        this.nextItem = null;
        this.pos = { seg: m.seg, played: 0, buffered: this.pos.buffered, at: m.at };
        this.dispatchEvent(new Event("advance"));
        this.emit("loadedmetadata");
        this.maybeNext();
      }
    } else if (m.t === "ended" && m.last && m.seg === this.cur && !this.next) {
      this.setPaused(true);
      this.emit("ended");
    }
  }
}

function concat(a, b) { const c = new Uint8Array(a.length + b.length); c.set(a); c.set(b, a.length); return c; }

// ---- a window without AudioWorklet: one <audio> element, a song at a time -------------------------------------------
export class ElementEngine extends EventTarget {
  constructor() {
    super();
    this.el = new Audio();
    this.el.preload = "auto";
    this.item = null;
    this.nextItem = null;
    for (const ev of ["play", "pause", "loadedmetadata", "timeupdate"]) this.el.addEventListener(ev, () => this.dispatchEvent(new Event(ev)));
    this.el.addEventListener("ended", () => {
      if (this.nextItem) { this.load(this.nextItem); this.nextItem = null; this.dispatchEvent(new Event("advance")); }
      else this.dispatchEvent(new Event("ended"));
    });
    this.el.addEventListener("error", () => {             // a format the window can't play (ALAC): asked again as WAV
      if (this.item && !this.el.src.includes("wav=")) { this.el.src = url("/audio", { path: this.item.src, wav: true }); this.el.play().catch(() => {}); }
      else this.dispatchEvent(Object.assign(new Event("error"), { item: this.item }));
    });
    this.chain = null;
  }

  get paused() { return this.el.paused; }
  get duration() { return this.el.duration; }
  get currentTime() { return this.el.currentTime; }
  set currentTime(t) { this.el.currentTime = t; }
  get volume() { return this.el.volume; }
  set volume(v) { this.el.volume = v; }

  wire() {                                                 // through Web Audio, for the scope
    const c = audioContext();
    if (!c || this.chain) return;
    this.chain = new Chain(c);
    c.createMediaElementSource(this.el).connect(this.chain.input);
  }
  tapPoint() { this.wire(); return this.chain?.tapPoint; }

  async load(item, { time = 0, paused = false } = {}) {
    this.item = item;
    this.el.src = url("/audio", { path: item.src });
    if (time) {
      const seek = () => { this.el.currentTime = time; };
      if (this.el.readyState >= 1) seek(); else this.el.addEventListener("loadedmetadata", seek, { once: true });
    }
    if (!paused) await this.play().catch(() => {});
  }

  setNext(item) { this.nextItem = item; }
  play() { this.wire(); audioContext()?.resume(); return this.el.play(); }
  pause() { this.el.pause(); }
  stop() { this.el.pause(); this.el.removeAttribute("src"); this.el.load(); this.item = this.nextItem = null; }
}

/** The window's player: gapless where the window can, else a song at a time. */
export function makeEngine() {
  try { if (Engine.supported()) return new Engine(); } catch { /* fall back */ }
  return new ElementEngine();
}
