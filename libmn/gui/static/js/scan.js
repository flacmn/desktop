// Tools › Scan audio: every song of every album decoded and measured on the server (audio_scan in service.py), each
// album's report kept and shown on its page as its Audio report, then the damage check of every FLAC (Check library's
// Damaged files line reads it). Asks first with its time (askLong), runs on the library jobs' queue, Cancel keeps the
// albums done. This page lists the albums whose report found something, each opening its Audio report.

import { api, on, waitJob, jobs } from "./api.js";
import { h, clear, toast, errorText, qualityNote, stopButton, plural } from "./ui.js";
import { askLong, duration, timeLeft, busyJob } from "./activity.js";
import { getSettings } from "./settings.js";

const st = { el: null, data: null, job: null, progress: null, asking: false, error: "" };

// a listener's problem in a word (decide.listener_facts' kinds; mono is a fact, not listed here)
const FACT_WORDS = {
  damaged: "Damaged",
  speed: "Wrong speed",
  emphasis: "Too bright",
  inverted: "Out of phase",
  clipped: "Clipped",
  gaps: "Gaps between songs",
  missing: "Missing songs",
};

on("audio-report", () => {
  if (st.el?.isConnected && !st.job) load();
});

/** Show Scan audio in `el` (Tools' card). */
export function showScan(el) {
  st.el = el;
  st.asking = false;
  render();
  load();
}

async function load() {
  try {
    st.data = await api("/audio/summary");
    st.error = "";
  } catch (e) {
    st.error = errorText(e);
  }
  // a scan started elsewhere (an album's Scan this album, or this page before a reload): follow it here
  if (st.data?.running && !st.job) follow(st.data.running);
  render();
}

/** Scan the library: the albums changed since their last scan, or every album (`force`). */
async function start(force = false) {
  st.asking = false;
  try {
    const { job_id } = await api("/audio/scan", { method: "POST", body: force ? { force: true } : {} });
    follow(job_id);
  } catch (e) {
    toast(`Couldn't start Scan audio: ${errorText(e)}`, "bad", 8000);
  }
}

async function follow(id) {
  st.job = id;
  st.progress = jobs.get(id)?.progress || null;
  render();
  try {
    const r = await waitJob(id, (p) => {
      st.progress = p;
      render();
    });
    if (r && !r.total) {
      // one album's scan (Scan this album): nothing to say for the library
    } else if (r) {
      const found = r.problems ? `${plural(r.problems, "album")} with something found` : "nothing found";
      const same = r.skipped ? ` · ${r.skipped} unchanged` : "";
      toast(
        r.stopped
          ? `Scan audio stopped at ${r.albums} of ${r.total} albums${same} · ${found}`
          : `Scanned ${r.scanned ?? r.albums} albums${same} · ${found}`,
        r.problems ? "" : "good",
        7000,
      );
    }
  } catch (e) {
    if (String(e.message) !== "cancelled") toast(`Scan audio failed: ${errorText(e)}`, "bad", 8000);
  }
  st.job = null;
  st.progress = null;
  load();
}

/** "Song 40 of 610 · 3 of 57 albums done · 12 min left", or what it waits for. Songs are measured several at once,
 *  across albums, and counted as they finish. */
function runningText() {
  const j = st.job && jobs.get(st.job),
    p = st.progress || j?.progress;
  if (!p && (!j || j.state === "queued")) {
    const b = busyJob();
    return b && b.id !== st.job ? `Waiting for ${b.title || b.label} to finish` : "Starting";
  }
  let words = "Starting";
  if (p?.stage === "albums" && p.total)
    words = `Song ${p.index} of ${p.total}` + (p.albums > 1 ? ` · ${p.album} of ${p.albums} albums done` : "");
  else if (p?.stage === "damage")
    words = p.total ? `Checking files for damage: ${p.index} of ${p.total}` : "Checking files for damage";
  const left = j ? timeLeft({ ...j, progress: p }) : null;
  return left != null ? `${words} · ${duration(left)} left` : words;
}

function bar() {
  const p = st.progress;
  const pct = p?.total ? Math.round((100 * p.index) / p.total) : 0;
  return h(
    "div.progress" + (p?.total ? "" : ".indeterminate"),
    h("i", { style: { width: p?.total ? `${pct}%` : "" } }),
  );
}

// what Scan audio checks: damage, and with Settings' Quality check on its two calls
const scanWhat = () =>
  getSettings().quality_check
    ? "Every song: damaged files, upscaled from 16-bit, made from an MP3, AAC or Vorbis file. Nothing is changed."
    : "Every song: damaged files. Nothing is changed.";

// Scan audio again asks: only the albums changed since their last scan, or everything
function ask(again) {
  return askLong({
    kind: "scan",
    title: again ? "Scan audio again" : "Scan audio",
    what: again
      ? "Albums changed since their last scan, or every album. Nothing is changed."
      : scanWhat(),
    startLabel: again ? "What changed" : "Scan audio",
    start: () => start(false),
    alt: again ? { label: "Everything", kind: "scan-all", start: () => start(true) } : null,
    back: again
      ? () => {
          st.asking = false;
          render();
        }
      : null,
  });
}

function row(a) {
  const q = a.quality || {};
  const words = [
    qualityNote({ verdict: q.verdict, cutoff_hz: q.cutoff_hz, codec: q.codec }),
    ...(a.facts || []).map((k) => FACT_WORDS[k]).filter(Boolean),
  ].filter(Boolean);
  const open = () => window.dispatchEvent(new CustomEvent("flacmn:audio-report", { detail: { folder: a.folder } }));
  return h(
    "li.report-item",
    h(
      "div.report-row",
      h(
        "button.report-open",
        { type: "button", onclick: open },
        h(
          "span.list-main",
          h("span.ellipsis", h("b", a.album || a.folder), a.artist ? h("span.dim", ` · ${a.artist}`) : null),
          h("span.ellipsis.small", words.join(" · ")),
        ),
      ),
      h("button.btn.secondary.sm", { type: "button", onclick: open }, "Audio report"),
    ),
  );
}

function render() {
  const el = st.el;
  if (!el || !el.isConnected || el.dataset.organize !== "scan") return;
  const d = st.data;
  const head = h(
    "div.card-head.report-head",
    h("h1.report-title", "Scan audio"),
    h("span.card-sub.grow.ellipsis", getSettings().quality_check ? "Damaged files and quality" : "Damaged files"),
  );
  if (st.error) return clear(el, head, h("p.small.clean-bad", st.error));
  if (!d) return clear(el, head, h("p.small", h("span.spinner"), " Reading…"));
  if (st.job) {
    return clear(
      el,
      head,
      h(
        "div.clean-wait",
        h(
          "span.small.ellipsis",
          runningText() + (st.progress?.folder && st.progress.stage === "albums" ? ` · ${st.progress.folder}` : ""),
        ),
        bar(),
        h("div.row", stopButton(st.job)),
      ),
      d.found.length ? h("ul.report-list", ...d.found.map(row)) : null,
    );
  }
  const last = d.last || {};
  if (!last.at) return clear(el, head, h("div.clean-body", ask(false)));
  const when = new Date(last.at * 1000).toLocaleDateString([], { dateStyle: "medium" });
  const summary = h(
    "div.row.scan-summary",
    h(
      "span.small.grow",
      `Scanned ${when} · ${d.scanned} of ${d.albums} albums` +
        (last.stopped ? " · stopped" : "") +
        (d.found.length ? "" : " · nothing found"),
    ),
    st.asking
      ? null
      : h(
          "button.btn.secondary.sm",
          {
            type: "button",
            onclick: () => {
              st.asking = true;
              render();
            },
          },
          "Scan audio again",
        ),
  );
  clear(
    el,
    head,
    summary,
    st.asking ? h("div.clean-body", ask(true)) : null,
    d.found.length ? h("ul.report-list", ...d.found.map(row)) : null,
  );
}

// the time left counts down while it runs
setInterval(() => {
  if (st.job) render();
}, 5000);
