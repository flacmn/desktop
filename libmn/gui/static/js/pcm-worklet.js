// The gapless player's sound (engine.js): songs arrive as float PCM, stereo interleaved, each tagged with its segment
// (one song from one place in it), and are played one straight after another from one queue, so the last sample of
// a song is followed by the first of the next with nothing in between. It says when a segment starts and ends, and
// where it is, so the page knows which song is playing.
class Pcm extends AudioWorkletProcessor {
  constructor() {
    super();
    this.q = [];                  // [{seg, data: Float32Array, off}]
    this.ends = new Set();        // segments that have all their data
    this.cur = null;              // the segment playing
    this.played = 0;              // its frames played
    this.buffered = 0;            // frames waiting
    this.paused = true;
    this.blocks = 0;
    this.port.onmessage = (e) => this.msg(e.data);
  }

  msg(m) {
    if (m.t === "data") { this.q.push({ seg: m.seg, data: m.data, off: 0 }); this.buffered += m.data.length / 2; }
    else if (m.t === "end") this.ends.add(m.seg);
    else if (m.t === "pause") this.paused = m.on;
    else if (m.t === "flush") { this.q = []; this.buffered = 0; this.cur = null; this.played = 0; this.ends.clear(); }
    else if (m.t === "cut") {    // everything after the segment playing goes (the next song changed)
      this.q = this.q.filter((c) => c.seg === m.keep);
      this.buffered = this.q.reduce((n, c) => n + (c.data.length - c.off) / 2, 0);
      for (const s of [...this.ends]) if (s !== m.keep) this.ends.delete(s);
    }
    this.report();
  }

  report() { this.port.postMessage({ t: "pos", seg: this.cur, played: this.played, buffered: this.buffered, at: currentTime }); }

  process(_inputs, outputs) {
    const out = outputs[0], L = out[0], R = out[1] || out[0], n = L.length;
    let i = 0;
    if (!this.paused) {
      while (i < n && this.q.length) {
        const c = this.q[0];
        if (c.seg !== this.cur) {
          if (this.cur !== null) this.port.postMessage({ t: "ended", seg: this.cur });
          this.cur = c.seg; this.played = 0;
          this.port.postMessage({ t: "started", seg: c.seg, at: currentTime + i / sampleRate });
        }
        const take = Math.min(n - i, (c.data.length - c.off) >> 1), d = c.data;
        for (let k = 0, o = c.off; k < take; k++, o += 2) { L[i + k] = d[o]; R[i + k] = d[o + 1]; }
        c.off += take * 2; i += take; this.played += take; this.buffered -= take;
        if (c.off >= d.length) this.q.shift();
      }
      if (i < n && this.cur !== null && !this.q.length && this.ends.has(this.cur)) {
        this.port.postMessage({ t: "ended", seg: this.cur, last: true });
        this.ends.delete(this.cur); this.cur = null;
      }
    }
    for (; i < n; i++) { L[i] = 0; R[i] = 0; }
    if (++this.blocks % 8 === 0) this.report();         // about 40 times a second at 48 kHz
    return true;
  }
}
registerProcessor("flacmn-pcm", Pcm);
