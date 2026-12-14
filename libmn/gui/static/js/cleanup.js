// Tools › Clean tags and Tools › Even loudness, each a card of its own. Each is looked at first and undone where it can be. The page shows one tool: the card chosen (the element's
// `data-organize`, "cleanup" or "loudness").
//   Tidy tags      tidy.py's rules (guests out of titles, spaces, capitals, an artist's spelling, junk tags, sort
//                  names), each with a tick and examples; Write, then Undo last tidy (the old values kept)
//   Even loudness  ReplayGain 2.0 tags on every album without them (loudness.py, EBU R128, nothing else changes)
// Paper and charcoal like the rest of Health check: nothing here is an album's own page.
// The page is a checklist: each tool one line with its state (Not run, Waiting, Running with
// the time left, Review, Done, Stopped); a line opens the tool across the page, alone. Starting one asks first, with
// how long it may take (askLong in activity.js). The jobs run one at a time on the server, so a second one waits its
// turn; Cancel stops the one running and keeps what it found (its list, as far as it got, can still be reviewed).

import { api, stopJob, jobs, waitJob } from "./api.js";
import { h, clear, icon, toast, errorText, working, stopButton, plural } from "./ui.js";
import { askLong, duration, timeLeft, busyJob } from "./activity.js";

const st = {
  el: null,
  back: null,
  changed: null,
  tidy: null,
  loud: null, // each: { busy, job, progress, result, error, at }
  ticks: new Set(),
  tidies: [],
  undoAsk: false,
  open: null, // the tool shown: "tidy" (Clean tags) or "loud" (Even loudness)
  panel: "", // the card it belongs to: "cleanup" or "loudness"
  ask: null, // the tool whose warning is showing, and what Start runs
};
const KIND = { tidy: "tidy", loud: "loudness" }; // the estimate (estimates.py)

/** Ask before a long job (the warning with its estimate), then start it. */
function ask(key, start) {
  st.ask = { key, start };
  render();
}

/** Show Clean up in `el`; back() returns to Health check, changed() after files were rewritten. */
export function showCleanup(el, { back, changed } = {}) {
  Object.assign(st, { el, back, changed });
  st.panel = el.dataset.organize || "cleanup";
  st.open = st.panel === "loudness" ? "loud" : "tidy";
  st.ask = null;
  loadTidies();
  render();
}

async function loadTidies() {
  try {
    st.tidies = (await api("/cleanup/tidy/history")).tidies || [];
  } catch {
    st.tidies = [];
  }
  render();
}

/** Run one job for a section, keeping its progress and result on the page. */
async function run(key, path, body, into = "result") {
  st.ask = null;
  st[key] = { busy: true, job: null, progress: null, result: null, error: "", writing: into !== "result" };
  render();
  try {
    const { job_id } = await api(path, { method: "POST", body: body || {} });
    st[key].job = job_id;
    st[key][into] = await waitJob(job_id, (p) => {
      st[key].progress = p;
      render();
    });
  } catch (e) {
    st[key].error = String(e.message) === "cancelled" ? "" : errorText(e);
  }
  st[key].busy = false;
  st[key].at = Date.now();
  render();
  return st[key][into];
}

/** Stop a tool's job: what it found so far is kept (the server ends it "stopped", with its result). */
async function stop(key) {
  const id = st[key]?.job;
  if (id) await stopJob(id);
}

const vals = (v) => [].concat(v ?? []).join(" / "); // a tag's values (none when it's removed)

/** A tool's job as the server last said (its state, when it started), for the time left. */
const jobOf = (s) => (s?.job && jobs.get(s.job)) || null;

/** "340 of 1,561 · about 6 min left", or what it waits for. */
function runningText(s) {
  const j = jobOf(s),
    p = s?.progress;
  if (!p && (!j || j.state === "queued")) {
    const b = busyJob();
    return b && b.id !== s?.job ? `Waiting for ${b.title || b.label} to finish` : "Starting";
  }
  const n =
    p?.index && p?.total ? `${Number(p.index).toLocaleString()} of ${Number(p.total).toLocaleString()}` : "Starting";
  const left = j ? timeLeft({ ...j, progress: p || j.progress }) : null;
  return left != null ? `${n} · ${duration(left)} left` : n;
}

function progressLine(key, what) {
  const s = st[key],
    p = s?.progress;
  return h(
    "div.clean-wait",
    h("span.small.ellipsis", `${what} · ${runningText(s)}${p?.folder ? ` · ${p.folder}` : ""}`),
    h(
      "div.progress" + (p?.total ? "" : ".indeterminate"),
      h("i", { style: { width: p?.total ? `${Math.round((100 * p.index) / p.total)}%` : "" } }),
    ),
    s?.job ? h("div.row", stopButton(s.job, { onStop: () => stop(key) })) : null,
  );
}

/** Said over a list made by a stopped look: it covers only the albums looked at before Cancel. */
function stoppedNote(r, what) {
  if (!r?.stopped) return null;
  const of = r.total ? ` of ${Number(r.total).toLocaleString()}` : "";
  const n = r.folders?.length ?? r.albums;
  return h(
    "p.small.clean-stopped",
    icon("alert"),
    ` Stopped at ${Number(n || 0).toLocaleString()}${of} albums. ${what} Look again for the rest.`,
  );
}

// Each tool is one bar: its name, what it does and its buttons. What it found (a list to confirm, progress, a result)
// shows under its bar, only while there's something to show.
const btn = (cls, label, onclick, opts = {}) =>
  h(
    `button.btn.sm.${cls}`,
    { type: "button", onclick, ...opts },
    opts.busy ? h("span.spinner") : null,
    ...[].concat(label),
  );

// ---- Tidy tags -------------------------------------------------------------------------------------------------------
function tidyLook() {
  st.undoAsk = false;
  ask("tidy", async () => {
    const r = await run("tidy", "/cleanup/tidy/look");
    if (r) st.ticks = new Set(r.rules.filter((x) => x.count && x.rule !== "caps").map((x) => x.rule));
    render();
  });
}

async function tidyApply() {
  const r = await run("tidy", "/cleanup/tidy/apply", { rules: [...st.ticks] }, "done");
  if (r) {
    const bad = (r.problems || []).length;
    toast(
      `${r.stopped ? "Stopped: tidied" : "Tidied"} ${plural(r.changes ?? 0, "tag")}` +
        `${bad ? `; ${plural(bad, "song")} skipped` : ""}`,
      bad ? "bad" : "",
    );
    st.changed?.();
    loadTidies();
  }
}

async function tidyUndo(last) {
  if (!st.undoAsk) {
    st.undoAsk = true;
    render();
    return;
  }
  st.undoAsk = false;
  st.undoing = true;
  render();
  try {
    const r = await api("/cleanup/tidy/undo", { method: "POST", body: { journal: last.journal } });
    toast(`Put back the tags of ${plural(r.written ?? 0, "song")}`);
    st.changed?.();
  } catch (e) {
    toast(errorText(e), "bad");
  }
  st.undoing = false;
  loadTidies();
}

function tidyActions(asking = false) {
  const s = st.tidy;
  const last = st.tidies.find((x) => !x.undone);
  const undo =
    last && !s?.busy
      ? btn(
          st.undoAsk ? "danger" : "secondary",
          [icon("refresh"), st.undoAsk ? `Put back ${plural(last.songs, "song")}?` : "Undo last tidy"],
          () => tidyUndo(last),
          {
            title: `Put back the tags of the ${last.songs} songs tidied ${new Date(last.at * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" })}`,
          },
        )
      : null;
  if (s?.result?.changes) {
    const chosen = s.result.rules.filter((r) => st.ticks.has(r.rule)).reduce((n, r) => n + r.count, 0);
    return [
      undo,
      btn("ghost", "Cancel", () => {
        st.tidy = null;
        render();
      }),
      btn("primary", `Write ${plural(chosen, "tag")}`, tidyApply, { disabled: !chosen }),
    ];
  }
  // under the warning its own Look starts it: one Look on the page
  if (asking) return [undo];
  return [
    undo,
    btn("secondary", s?.done || s?.note || s?.result || s?.error ? "Look again" : "Look", tidyLook, {
      disabled: s?.busy,
    }),
  ];
}

const EXAMPLES = 3;
function tidyBody() {
  const s = st.tidy;
  if (st.undoing)
    return working(`Putting back the tags of ${plural(st.tidies.find((x) => !x.undone)?.songs ?? 0, "song")}…`);
  if (s?.busy) return progressLine("tidy", s.writing ? "Writing the tags" : "Reading the tags");
  if (s?.error) return h("p.small.clean-bad", s.error);
  if (!s?.result) {
    const skipped = s?.done?.problems || [];
    if (!s?.note && !s?.done) return null;
    return h(
      "div.clean-stack",
      skipped.length
        ? h("ul.clean-list", ...skipped.map((p) => h("li.small.clean-bad", `${p.path}: ${p.reason}`)))
        : null,
      h("p.small", s.note || "Done."),
    );
  }
  const { rules, changes, songs } = s.result;
  const partly = stoppedNote(s.result, "These fixes are for those albums.");
  if (!changes) return h("div.clean-stack", partly, h("p.small", `${plural(songs, "song")} read: nothing to tidy.`));
  return h(
    "div.clean-stack",
    partly,
    h(
      "ul.clean-rules",
      ...rules
        .filter((r) => r.count)
        .map((r) => {
          const on = st.ticks.has(r.rule);
          return h(
            "li.clean-rule",
            h(
              "label.row",
              h("input", {
                type: "checkbox",
                checked: on,
                onchange: () => {
                  on ? st.ticks.delete(r.rule) : st.ticks.add(r.rule);
                  render();
                },
              }),
              h("b.grow", r.label),
              h("span.small.muted", `${plural(r.count, "tag")} · ${plural(r.albums, "album")}`),
            ),
            h("p.small.muted", r.about),
            // a few examples, not a list that scrolls inside the page
            h(
              "ul.clean-list.clean-examples",
              ...r.examples
                .slice(0, EXAMPLES)
                .map((c) =>
                  h(
                    "li.clean-change",
                    h("span.ellipsis.muted", { title: vals(c.old) }, vals(c.old) || "(empty)"),
                    icon("forward"),
                    h("span.ellipsis", { title: vals(c.new) }, vals(c.new) || "(removed)"),
                    h("span.ellipsis.small.muted.clean-where", `${c.key} · ${c.album}`),
                  ),
                ),
              r.count > EXAMPLES ? h("li.small.muted.clean-more", `and ${r.count - EXAMPLES} more`) : null,
            ),
          );
        }),
    ),
  );
}

// ---- Even loudness ---------------------------------------------------------------------------------------------------
function loudActions() {
  const busy = st.loud?.busy;
  return [
    btn("ghost", "Measure all again", () => ask("loud", () => run("loud", "/cleanup/loudness", { again: true })), {
      disabled: busy,
      title: "Re-measure every album",
    }),
    btn("secondary", "Measure", () => ask("loud", () => run("loud", "/cleanup/loudness")), { disabled: busy }),
  ];
}

function loudBody() {
  const s = st.loud;
  if (s?.busy) return progressLine("loud", "Measuring album");
  if (s?.error) return h("p.small.clean-bad", s.error);
  const r = s?.result;
  if (!r) return null;
  return h(
    "div.clean-stack",
    r.stopped ? h("p.small.clean-stopped", icon("alert"), " Stopped; measured albums keep their tags.") : null,
    h(
      "p.small",
      `${plural(r.measured, "album")} measured and tagged` +
        (r.had ? `, ${r.had} had their tags already` : "") +
        (r.failed.length ? `, ${r.failed.length} couldn't be measured` : "") +
        ".",
    ),
    r.failed.length
      ? h("ul.clean-list", ...r.failed.map((f) => h("li.small.clean-bad", `${f.folder}: ${f.reason}`)))
      : null,
  );
}

// ---- the page --------------------------------------------------------------------------------------------------------
const SECTIONS = [
  [
    "tidy",
    "Clean tags",
    "Guests out of titles, stray spaces, one spelling per artist, junk tags, sort names",
    tidyActions,
    tidyBody,
  ],
  ["loud", "Even loudness", "ReplayGain tags: one loudness; audio unchanged", loudActions, loudBody],
];

function openTool([key, title, about, actions, body]) {
  const s = st[key];
  const asking = st.ask?.key === key;
  const below = asking ? null : body();
  // nothing found yet and nothing running: the warning first, then Start (the tool's own buttons start a job again)
  const first = !s?.busy && !s?.result && !s?.done && !s?.error && !s?.note;
  const askBox =
    asking || first
      ? askLong({
          kind: KIND[key],
          title,
          what: about,
          start: () => (asking ? st.ask.start() : FIRST[key]()),
          back: asking
            ? () => {
                st.ask = null;
                render();
              }
            : null,
          startLabel: key === "loud" ? "Measure" : "Look",
        })
      : null;
  return h(
    "div.clean-open",
    h(
      "div.clean-open-head",
      h("span.grow"),
      // under the warning the tool's own buttons would only repeat Start; Tidy keeps its Undo last tidy there
      askBox && key !== "tidy" ? null : h("div.clean-actions", ...actions(!!askBox).filter(Boolean)),
    ),
    askBox || below ? h("div.clean-body", askBox || null, below) : null,
  );
}

// What Start does on a tool's warning when nothing has been looked at yet
const FIRST = {
  tidy: async () => {
    const r = await run("tidy", "/cleanup/tidy/look");
    if (r) st.ticks = new Set(r.rules.filter((x) => x.count && x.rule !== "caps").map((x) => x.rule));
    render();
  },
  loud: () => run("loud", "/cleanup/loudness"),
};

function render() {
  const el = st.el;
  if (!el || !el.isConnected || el.dataset.organize !== st.panel) return; // the element shows another tool now
  const open = SECTIONS.find(([key]) => key === st.open);
  const head = h("div.card-head.report-head", h("h1.report-title", open[1]), h("span.card-sub.grow.ellipsis", open[2]));
  clear(el, head, openTool(open));
}

// the time left counts down, and a job started elsewhere shows as waiting or running, without an event of this page's
setInterval(() => {
  if (Object.keys(KIND).some((k) => st[k]?.busy)) render();
}, 5000);
