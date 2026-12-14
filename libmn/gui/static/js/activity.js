// The long library jobs, wherever the window is: what's running and what waits, as one strip under the top bar with its
// progress, the time left and Cancel; before any of them starts, a warning with how long it may take (`askLong`). The
// jobs run one at a time on the server (gui/jobs.py, LIBRARY_KINDS); Cancel stops the one running and keeps what it has
// done (it ends "stopped", with its results). estimates   /api/estimates: each job's seconds on this library and on the
// 50 GB example (libmn/estimates.py)

import { api, cancelJob, on } from "./api.js";
import { h, clear, icon, toast, errorText, stopButton, plural, fmtBytes } from "./ui.js";

const live = new Map(); // job id -> the latest summary of each library job queued or running
let stripEl = null,
  est = null,
  estAt = 0,
  ended = null;

/** "about 22 min", "about 1 h 10 min", "under a minute": a time to the nearest sensible step. */
export function duration(s) {
  if (s == null || !isFinite(s)) return "";
  if (s < 60) return "under a minute";
  const min = Math.round(s / 60);
  if (min < 60) return `about ${min} min`;
  const hr = Math.floor(min / 60),
    rest = Math.round((min % 60) / 5) * 5;
  return `about ${hr} h${rest ? ` ${rest} min` : ""}`;
}

/** The estimates, fetched again when older than a minute (the library's size is walked on the server). */
export async function estimates(fresh = false) {
  if (est && Date.now() - estAt < (fresh ? 10000 : 60000)) return est; // fresh: what's running may have changed
  try {
    est = await api("/estimates");
    estAt = Date.now();
  } catch {
    /* keep the last */
  }
  return est;
}

/** Time left for a running job, from its own pace once it's a little way in; else the estimate. Scan audio counts
 *  songs in `index` / `total` as they finish, so its pace is the songs'. */
export function timeLeft(job) {
  const p = job.progress || {};
  const elapsed = job.started ? Date.now() / 1000 - job.started : 0;
  if (p.total && p.index >= 3 && elapsed >= 8 && p.index < p.total) return (elapsed / p.index) * (p.total - p.index);
  // one album (Scan this album): its songs set the pace
  if (p.total === 1 && p.songs && p.song >= 3 && elapsed >= 8) return (elapsed / (p.song - 1)) * (p.songs - p.song + 1);
  // a job sized on the server for what it was asked (Scan audio on chosen albums), not the whole library
  if (p.estimate != null) return Math.max(0, p.estimate - elapsed);
  const s = est?.jobs?.[job.kind]?.seconds;
  return s != null ? Math.max(0, s - elapsed) : null;
}

/** The warning before a long job: what it does, the 50 GB example, this library's estimate, and Start or Not now.
 *  `kind` names the estimate (estimates.py), `title` the job ("Check files for damage"), `what` one sentence about
 *  it. Returns an element; `start(ticked)` runs on Start, `back()` on Not now. `also` adds a tick for a second job run
 *  after it ({kind, label}: Check library's "Also check every file for damage"), with that job's own estimate. `alt`
 *  ({label, kind, start}) is a second way to run it, with its own estimate (Scan audio again: what changed, or
 *  everything). */
export function askLong({ kind, title, what, start, back, startLabel = "Start", also = null, alt = null }) {
  const tick = also ? h("input", { type: "checkbox" }) : null;
  const alsoEst = also ? h("span.long-ask-also-est") : null;
  const box = h(
    "div.long-ask",
    h("div.long-ask-head", icon("clock"), h("b", `${title}?`)),
    what ? h("p", what) : null,
    h("p.long-ask-est", "Estimating…"),
    also ? h("label.check.long-ask-also", { title: also.tip || "" }, tick, h("span", also.label, alsoEst)) : null,
    h(
      "div.row.long-ask-acts",
      h("button.btn.primary.sm", { type: "button", onclick: () => start(!!tick?.checked) }, startLabel),
      alt ? h("button.btn.secondary.sm", { type: "button", onclick: () => alt.start() }, alt.label) : null,
      back ? h("button.btn.secondary.sm", { type: "button", onclick: () => back() }, "Not now") : null,
    ),
  );
  estimates(true).then((e) => {
    const j = e?.jobs?.[kind],
      lib = e?.library;
    const lines = [];
    // the example and yours in one line
    const est = [];
    if (j?.example_seconds != null) {
      // the warning for the long ones; a quick one says the same example without calling it long
      const lead = j.example_seconds >= 300 ? "Takes a long time on a large library" : "Larger libraries take longer";
      est.push(`${lead}: ${duration(j.example_seconds)} per ${fmtBytes(e.example.bytes)}. `);
    }
    // a rescan reads only the albums changed since their last scan
    const changed = kind === "scan" && e?.scan && e.scan.albums < e.scan.of ? e.scan : null;
    if (j?.seconds != null && changed)
      est.push(h("b", `Yours: ${changed.albums} of ${plural(changed.of, "album")} changed, ${duration(j.seconds)}.`));
    else if (j?.seconds != null && lib)
      est.push(h("b", `Yours, ${fmtBytes(lib.bytes)} and ${plural(lib.songs, "song")}: ${duration(j.seconds)}.`));
    const other = alt && e?.jobs?.[alt.kind];
    if (other?.seconds != null) est.push(` ${alt.label}: ${duration(other.seconds)}.`);
    if (est.length) lines.push(h("p", ...est));
    if (e?.busy) lines.push(h("p", `Starts after ${e.busy.title || e.busy.label}.`));
    const a = also && e?.jobs?.[also.kind];
    if (alsoEst && a?.seconds != null) alsoEst.textContent = `: ${duration(a.seconds)} more on yours`;
    box.querySelector(".long-ask-est")?.replaceWith(...lines);
  });
  return box;
}

/** The library job running or waiting now (or null), for a tool that has to wait its turn. */
export function busyJob() {
  const all = [...live.values()];
  return all.find((j) => j.state === "running") || all.sort((a, b) => a.created - b.created)[0] || null;
}

function track(job) {
  if (!job?.library) return;
  if (job.state === "queued" || job.state === "running") live.set(job.id, { ...(live.get(job.id) || {}), ...job });
  else if (live.has(job.id)) {
    live.delete(job.id);
    ended = { job, at: Date.now() }; // "Done" or "Stopped, results kept" for a few seconds
    setTimeout(render, 6500);
  }
  render();
}

// the screen each job is run from: a click on its row goes there; main.js opens it on "flacmn:job-open"
const SCREEN = {
  tidy: "Clean tags",
  loudness: "Even loudness",
  scan: "Scan audio",
  organize: "Organize files",
  health: "Check library",
  integrity: "Scan audio",
  "health-merge": "Check library",
  "same-files": "Check library",
  confirm: "Check library",
};
const openJob = (job) => window.dispatchEvent(new CustomEvent("flacmn:job-open", { detail: { kind: job.kind } }));

function line(job) {
  const p = job.progress || {};
  const name = job.title || job.label;
  if (job.state === "queued") {
    return h(
      "div.activity-row.waiting",
      h("span.activity-name", `Next: ${name}`),
      h("span.grow"),
      h("button.btn.ghost.sm", { type: "button", onclick: () => cancel(job) }, "Cancel"),
    );
  }
  const n = p.total ? `${Number(p.index || 0).toLocaleString()} of ${Number(p.total).toLocaleString()}` : "Starting";
  const left = timeLeft(job);
  const pct = p.total ? Math.round((100 * (p.index || 0)) / p.total) : 0;
  const where = SCREEN[job.kind];
  const body = [
    h("span.spinner"),
    h("span.activity-name", name),
    h("span.activity-n", n),
    h("div.progress.busy" + (p.total ? "" : ".indeterminate"), h("i", { style: { width: p.total ? `${pct}%` : "" } })),
    h("span.activity-left", left != null ? `${duration(left)} left` : ""),
  ];
  return h(
    "div.activity-row",
    where
      ? h("button.activity-open", { type: "button", title: `Open ${where}`, onclick: () => openJob(job) }, ...body)
      : body,
    h("span.grow"),
    stopButton(job.id, { stopping: job.stopping }),
  );
}

async function cancel(job) {
  try {
    await cancelJob(job.id);
  } catch (e) {
    toast(errorText(e), "bad");
  }
}

function render() {
  if (!stripEl) return;
  const rows = [...live.values()]
    .sort((a, b) => (a.state === "running" ? -1 : 0) - (b.state === "running" ? -1 : 0) || a.created - b.created)
    .map(line);
  // a quiet job (a read whose screen shows what it found) says nothing when it ends well
  if (!rows.length && ended && !(ended.job.quiet && ended.job.state === "done") && Date.now() - ended.at < 6000) {
    const j = ended.job,
      name = j.title || j.label;
    const said =
      j.state === "stopped"
        ? `${name} stopped; results kept.`
        : j.state === "done"
          ? `${name} finished.`
          : j.state === "failed"
            ? `${name} failed: ${j.error || ""}`
            : `${name} cancelled.`;
    rows.push(h("div.activity-row.ended", icon(j.state === "failed" ? "alert" : "check"), h("span", said)));
  }
  stripEl.hidden = !rows.length;
  clear(stripEl, ...rows);
}

/** Show the strip in `el` (under the top bar) and keep it up to date. */
export function mountActivity(el) {
  stripEl = el;
  on("job", (e) => track(e.job));
  on("progress", (e) => {
    const j = live.get(e.job_id);
    if (j) {
      j.progress = e;
      render();
    }
  });
  on("connected", () =>
    api("/jobs")
      .then((list) => list.forEach(track))
      .catch(() => {}),
  );
  api("/jobs")
    .then((list) => list.forEach(track))
    .catch(() => {});
  estimates();
  setInterval(() => {
    if (live.size) render();
  }, 5000); // the time left counts down between progress events
}
