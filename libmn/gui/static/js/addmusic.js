// Add Music: every way music comes into the library (libmn/capture and libmn/cd).
// One tab. The switch at the top picks the source: Files and CD sit in one frame of the same size under it.
//   Files    downloads from a folder or a zip: the albums found, then each filed into the library (importfiles.js,
//            inbox.js).
//   CD       the CD screen (cd.js): rip a disc. (Burning one is in Send Music › Burn a CD.)
//   Digital  the recordings on the left (a new one, or one still being
//            split and named); on the right, two steps for the one chosen:
//     Record  the album meter (the input level, from the loudest point of the whole album: play it through, or just
//             record, and it keeps the loudest heard since the gain was last set), the sides recorded, and Record.
//     Tracks  an album, a single, or a song added to a Various Artists collection, the release on MusicBrainz, the
//             tags, each side's waveform with its split points (drag to move, double-click to add, click to listen),
//             the tracks, and Add to library.
// A digital input can record this Mac's own sound (a video, a browser: anything it plays), with a quality check: a
// song playing in flacmn recorded back and compared with its file sample by sample (capture/loopback.py).

import { api, on, url, waitJob } from "./api.js";
import { h, clear, icon, chip, fmtTime, toast, errorText, partTabs, plural, kHz } from "./ui.js";
import { mountCd, show as showCd, discChanged as cdDiscChanged } from "./cd.js";
import { mountImport, show as showImport, progress as importProgress } from "./importfiles.js";
import * as playback from "./player.js";

const SOURCES = [
  ["files", "Files"],
  ["cd", "CD"],
  ["digital", "Digital"],
];
const OFFERED = ["files", "cd"];
const KIND = { minidisc: "MiniDisc", digital: "Digital input" };
const MEDIA = { minidisc: "MiniDisc", digital: "" };
// (RELEASETYPE): a single files as "Title (Year) [Single]", a track goes on the end of the Various Artists
// album ("Various Artists/Various Artists")
const TYPES = [
  ["album", "Album"],
  ["single", "Single"],
  ["compilation", "Track"],
];
const DIGITAL = ["digital", "minidisc"];
const VERDICT = {
  ok: ["OK", "good"],
  gaps: ["Dropped audio", "bad"],
  clipped: ["Clipped", "warn"],
  interrupted: ["Cut off", "warn"],
};
const SILENCE_STOP = 20;

const state = {
  source: "files", // files | cd | digital
  transfers: [], // GET /api/capture/transfers
  inputs: null, // GET /api/capture/inputs
  open: null, // the transfer shown, or "new"
  step: "record", // record | tracks
  job: null, // {id, kind: "record" | "monitor"}
  live: null, // the last progress event of that job
  draft: { input: "", rate: 0, media: "minidisc" },
  // tracks
  sides: {}, // name -> {seconds, waveform, span, gaps, points: [s], titles: [{title, artist, disc, ...}]}
  meta: null, // {albumartist, album, date, ...} without tracks
  media: "",
  release: null, // the chosen release's summary and plan
  lookup: null,
  looking: false,
  dest: null,
  fades: true,
  filing: null,
  filed: null,
  check: null, // the sound check: {job, live, result, error}
};
let view,
  cdBox,
  recBox,
  filesBox,
  left,
  right,
  head;
const els = {};

export function mountAddMusic(viewEl) {
  view = viewEl;
  filesBox = h("div.add-box.add-files.frame.single");
  cdBox = h("div.add-box.add-cd.frame");
  recBox = h("div.add-box.add-rec.frame");
  left = h("div.card.list-card.add-left");
  right = h("div.pane.add-pane");
  recBox.append(left, right);
  view.classList.add("frame-view");
  head = h("div.frame-head");
  view.append(head);
  view.append(filesBox, cdBox, recBox);
  mountCd(cdBox);
  mountImport(filesBox);
  on("progress", (e) => {
    importProgress(e);
    if (!state.job || e.job_id !== state.job.id) return;
    state.live = e;
    renderLive();
  });
  playback.onChange(() => paintCheck());
  on("job", (e) => {
    if (state.job && e.job.id === state.job.id && ["done", "failed", "cancelled"].includes(e.job.state))
      jobEnded(e.job);
  });
}

/** The tab was opened. */
export async function show() {
  paintBoxes();
  if (state.source === "cd") return showCd();
  if (state.source === "files") return showImport();
  await loadTransfers();
  render();
}

/** Add Music › Files, at the albums waiting to be filed (the `flacmn:inbox` event). */
export function openFiles() {
  state.source = "files";
  state.open = null;
  if (isShown()) show();
}

/** A CD went in or came out (main.js polls): the CD screen hears about it; a new disc opens on it. */
export function discChanged(status) {
  const was = !!lastDisc;
  lastDisc = status.present && status.disc_kind ? status.disc_kind : null;
  cdDiscChanged(status);
  // an audio CD going in opens on Rip (a blank one is for Send Music › Burn a CD)
  if (lastDisc === "audio" && !was && !state.job) {
    state.source = "cd";
    if (isShown()) show();
  }
}
let lastDisc = null;
const isShown = () => view && view.classList.contains("active");

// no sub-line: each source's page says it under its own title
const SOURCE_WHAT = { files: "", cd: "" };
function sourceSwitch() {
  return partTabs(
    "Where the music comes from",
    SOURCES.filter(([k]) => OFFERED.includes(k)).map(([k, label]) => [k, label, SOURCE_WHAT[k], ""]),
    state.source,
    (k) => {
      if (state.source === k) return;
      state.source = k;
      state.open = null;
      show();
    },
  );
}

function paintBoxes() {
  if (head) clear(head, sourceSwitch());
  filesBox.hidden = state.source !== "files";
  cdBox.hidden = state.source !== "cd";
  recBox.hidden = ["cd", "files"].includes(state.source);
}

// ---- the left card: recordings of this kind ---------------------------------------------------------------------------
async function loadTransfers() {
  try {
    state.transfers = (await api("/capture/transfers")).transfers;
  } catch (e) {
    state.transfers = [];
    toast(errorText(e), "bad");
  }
}

const ofSource = (t) => DIGITAL.includes(t.source);
const songOf = (plan) => Object.values(plan?.sides || {})[0]?.titles?.[0]?.title || "";
const titleOf = (t) =>
  (t.plan?.meta?.releasetype === "compilation" && songOf(t.plan)
    ? `${songOf(t.plan)} · ${t.plan.meta.album || "Various Artists"}`
    : "") ||
  t.plan?.meta?.album ||
  t.filed?.folder?.split("/").pop() ||
  `${KIND[t.source]}${t.speed ? ` · ${t.speed}` : ""}`;

function render() {
  paintBoxes();
  renderLeft();
  renderRight();
}

function renderLeft() {
  const list = state.transfers.filter(ofSource);
  clear(
    left,
    h(
      "div.list-head",
      sourceSwitch(),
      h(
        "button.btn.secondary" + (state.open === "new" ? ".on" : ""),
        { type: "button", onclick: () => openTransfer("new") },
        icon("plus"),
        "New recording",
      ),
    ),
    h(
      "ul.list.scroll",
      { "aria-label": "Recordings" },
      ...list.map((t) =>
        h(
          "li",
          h(
            "button.list-row" + (state.open?.id === t.id ? ".on" : ""),
            { type: "button", onclick: () => openTransfer(t) },
            h("span.thumb.lg", icon("music")),
            h(
              "span.list-main",
              h("b.ellipsis", titleOf(t)),
              h(
                "span.list-sub.ellipsis",
                [
                  t.sides.length
                    ? DIGITAL.includes(t.source)
                      ? "Recorded"
                      : `${plural(t.sides.length, "side")}`
                    : "Nothing yet",
                  t.seconds ? fmtTime(t.seconds) : "",
                  t.created.slice(0, 10),
                ]
                  .filter(Boolean)
                  .join(" · "),
              ),
            ),
            h(
              "span.list-side",
              t.filed?.folder
                ? chip("In library", "good", { dot: true })
                : state.job && t.id === state.open?.id && state.job.kind === "record"
                  ? chip("Recording", "bad", { dot: true })
                  : null,
            ),
          ),
          state.job && t.id === state.open?.id
            ? null
            : state.deleting === t.id
              ? h(
                  "span.row.add-delete-ask",
                  h("button.btn.danger.sm", { type: "button", onclick: () => deleteTransfer(t) }, "Delete"),
                  h(
                    "button.btn.ghost.sm",
                    {
                      type: "button",
                      onclick: () => {
                        state.deleting = null;
                        renderLeft();
                      },
                    },
                    "Keep",
                  ),
                )
              : h(
                  "button.btn.ghost.sm.icon-only.add-delete",
                  {
                    type: "button",
                    title: "Delete this recording",
                    "aria-label": `Delete ${titleOf(t)}`,
                    onclick: () => {
                      state.deleting = t.id;
                      renderLeft();
                    },
                  },
                  icon("trash"),
                ),
        ),
      ),
      list.length ? null : h("li.empty", icon("music"), h("b", "No recordings yet")),
    ),
  );
}

/** The recording goes to the Trash; what was added to the library from it stays. */
async function deleteTransfer(t) {
  state.deleting = null;
  try {
    await api(`/capture/transfers/${t.id}`, { method: "DELETE" });
  } catch (e) {
    toast(errorText(e), "bad");
    return renderLeft();
  }
  state.transfers = state.transfers.filter((x) => x.id !== t.id);
  if (state.open?.id === t.id) {
    state.open = null;
    render();
  } else renderLeft();
  toast("Moved to the Trash", "good");
}

async function openTransfer(t) {
  if (state.job && state.open?.id !== t?.id) return toast("Stop the recording first", "warn");
  state.open = t;
  state.filed = null;
  if (t === "new") {
    state.step = "record";
    if (!state.inputs) await loadInputs();
  } else {
    const step = t.plan?.step === "tracks" ? "tracks" : null;
    state.step = t.sides.length && (step || t.filed?.folder) ? "tracks" : "record";
    restorePlan(t);
  }
  render();
  if (state.step !== "record") loadSides();
}

async function loadInputs() {
  try {
    state.inputs = await api("/capture/inputs");
  } catch (e) {
    state.inputs = { inputs: [], error: errorText(e) };
  }
}

async function refreshOpen() {
  if (!state.open || state.open === "new") return;
  try {
    state.open = await api(`/capture/transfers/${state.open.id}`);
  } catch {
    /* it stays as it was */
  }
  const i = state.transfers.findIndex((t) => t.id === state.open.id);
  if (i >= 0) state.transfers[i] = state.open;
  else state.transfers.unshift(state.open);
}

// ---- the right side ------------------------------------------------------------------------------------------------------
function renderRight() {
  const t = state.open;
  if (!t) {
    return clear(
      right,
      h(
        "div.empty",
        icon("music"),
        h("b", "Record a digital input"),
        h(
          "span",
          "The recording is saved as it arrives, bit for bit, then split into tracks and added to your library.",
        ),
      ),
    );
  }
  if (t === "new") return renderNew();
  const sub = [t.input.name, `${t.input.bits}-bit/${kHz(t.input.rate)} kHz`, t.equipment].filter(Boolean).join(" · ");
  clear(
    right,
    h(
      "div.section-head.add-head",
      h("div.stack.add-title", h("h2", titleOf(t)), h("span.muted.small.ellipsis", sub)),
      h(
        "div.segmented",
        { role: "tablist", "aria-label": "Step" },
        ...[
          ["record", "Record"],
          ["tracks", "Tracks"],
        ].map(([k, label]) =>
          h(
            "button" + (state.step === k ? ".on" : ""),
            {
              type: "button",
              role: "tab",
              disabled: k !== "record" && (!t.sides.length || state.job?.kind === "record"),
              onclick: () => goStep(k),
            },
            label,
          ),
        ),
      ),
    ),
    state.step === "record" ? renderRecord(t) : renderTracks(t),
  );
}

function goStep(k) {
  state.step = k;
  renderRight();
  if (k !== "record") loadSides();
  savePlan();
}

// ---- a new recording ---------------------------------------------------------------------------------------------------
function renderNew() {
  const all = state.inputs || { inputs: [] },
    d = state.draft;
  const ins = all;
  if (!ins.inputs.length) {
    return clear(
      right,
      h(
        "div.empty",
        icon("alert"),
        h("b", "No audio input found"),
        h("span", ins.error || "Connect an audio interface or a USB turntable, then look again."),
        h(
          "button.btn.secondary.sm",
          {
            type: "button",
            onclick: async () => {
              await loadInputs();
              renderRight();
            },
          },
          icon("refresh"),
          "Look again",
        ),
      ),
    );
  }
  const input = ins.inputs.find((i) => i.id === d.input) || ins.inputs[0];
  d.input = input.id;
  const rates = input.rates.length ? input.rates : [input.rate];
  if (!rates.includes(d.rate)) d.rate = rates.includes(96000) ? 96000 : rates[rates.length - 1];
  const field = (label, control) => h("label", label, h("span.field", control));
  clear(
    right,
    h("div.section-head", h("h2", "New digital recording")),
    h(
      "div.tag-fields.add-fields",
      field(
        "Input",
        h(
          "select",
          {
            onchange: (e) => {
              d.input = e.target.value;
              renderNew();
            },
          },
          ...ins.inputs.map((i) => h("option", { value: i.id, selected: i.id === input.id }, i.name)),
        ),
      ),
      field(
        "Format",
        h(
          "select",
          {
            disabled: input.kind === "file",
            onchange: (e) => {
              d.rate = Number(e.target.value);
            },
          },
          ...rates.map((r) => h("option", { value: r, selected: r === d.rate }, `${input.bits}-bit/${kHz(r)} kHz`)),
        ),
      ),
      input.kind === "system"
        ? field("From", h("span.small", "Whatever this Mac plays"))
        : field(
            "From",
            h(
              "select",
              {
                onchange: (e) => {
                  d.media = e.target.value;
                },
              },
              ...[
                ["minidisc", "MiniDisc"],
                ["dat", "DAT"],
                ["other", "Something else"],
              ].map(([v, l]) => h("option", { value: v, selected: d.media === v }, l)),
            ),
          ),
    ),
    input.kind === "system"
      ? h(
          "p.small.muted.add-note",
          "Records what this Mac plays, digitally, before it reaches the speakers: a video, a browser, any app. " +
            "The first time, macOS asks to let flacmn record the screen and system audio; only the sound is kept.",
        )
      : null,
    input.kind === "system" ? soundCheck(input) : null,
    h("div.send-go", h("span.grow"), h("button.btn.primary.lg", { type: "button", onclick: createTransfer }, "Start")),
  );
}

// ---- the sound check: a song playing in flacmn, recorded back and compared with its file ----------------------------------
function soundCheck(input) {
  els.check = h("div.add-check-body");
  els.checkInput = input;
  setTimeout(paintCheck); // once it's on the page
  return h(
    "section.add-check",
    { "aria-label": "Check the quality" },
    h(
      "div.section-head",
      h("h2", "Check the quality"),
      h("span.muted.small", "A song from your library, recorded back and compared"),
    ),
    els.check,
  );
}

const fmtDiff = (db) => `${Math.abs(db).toFixed(0)} dB`;

function checkVerdict(r) {
  if (r.bit_perfect)
    return [
      chip("Bit-perfect", "good", { dot: true }),
      h("span", `All ${r.seconds.toFixed(0)} s matched ${r.file} sample for sample.`),
    ];
  const why = [];
  if (r.resampled)
    why.push(
      `The song is ${r.source_rate / 1000} kHz and this Mac's sound is recorded at ${r.rate / 1000} kHz, so it was resampled on the way and can't match exactly.`,
    );
  if (Math.abs(r.gain_db) >= 0.01)
    why.push(`It came through ${fmtDb(r.gain_db)} dB from the file: turn flacmn's volume to full.`);
  if (r.inverted) why.push("It arrived upside down (inverted).");
  if (!r.resampled && Math.abs(r.gain_db) < 0.01)
    why.push(
      "Something changed it on the way: set the Mac's output to 48 kHz in Audio MIDI Setup, and turn off any sound effects or equaliser.",
    );
  const diff = r.difference_db;
  const left =
    diff === null
      ? null
      : diff <= -90
        ? `What's left differs by ${fmtDiff(diff)} below the music: far below hearing.`
        : diff <= -60
          ? `What's left differs by ${fmtDiff(diff)} below the music: inaudible.`
          : `What's left differs by only ${fmtDiff(diff)} below the music: audible on quiet passages.`;
  return [
    chip("Not bit-perfect", diff !== null && diff <= -90 ? "" : "warn", { dot: true }),
    h("span", [...why, left].filter(Boolean).join(" ")),
  ];
}

function paintCheck() {
  if (!els.check?.isConnected) return;
  const c = state.check || {},
    song = playback.track();
  const playing = song && !playback.audio.paused;
  if (c.job) {
    const live = c.live || {};
    return clear(
      els.check,
      h(
        "div.row.small.add-advice",
        h("span.spinner"),
        h(
          "span",
          live.stage === "compare"
            ? "Comparing with the file…"
            : `Recording ${(live.seconds || 0).toFixed(0)} of ${live.of || 10} s…`,
        ),
        h("span.grow"),
        h("button.btn.secondary.sm", { type: "button", onclick: stop }, "Stop"),
      ),
    );
  }
  const name = song ? song.title || song.path.split(/[\\/]/).pop() : "";
  clear(
    els.check,
    c.result ? h("div.row.small.add-advice.add-verdict", ...checkVerdict(c.result)) : null,
    c.error ? h("div.row.small.add-advice", chip("Couldn't check", "bad", { dot: true }), h("span", c.error)) : null,
    h(
      "div.row.small.add-advice",
      h(
        "span.muted",
        playing
          ? `Playing: ${name}`
          : "Play a song in flacmn first. A 48 kHz one, with the volume at full, can arrive bit-perfect.",
      ),
      h("span.grow"),
      h(
        "button.btn.secondary.sm",
        { type: "button", disabled: !playing || !!state.job, onclick: runCheck },
        icon("pulse"),
        "Check with this song",
      ),
    ),
  );
}

async function runCheck() {
  const song = playback.track();
  if (!song) return;
  state.check = { job: null, live: null };
  try {
    const { job_id } = await api("/capture/loopback", {
      method: "POST",
      body: { input: els.checkInput.id, path: song.path, at: playback.audio.currentTime },
    });
    state.check.job = job_id;
    paintCheck();
    state.check = {
      result: await waitJob(job_id, (e) => {
        state.check.live = e;
        paintCheck();
      }),
    };
  } catch (e) {
    state.check = { error: errorText(e) };
  }
  paintCheck();
}

async function createTransfer() {
  const d = state.draft;
  const source = d.input !== "system:mac" && d.media === "minidisc" ? "minidisc" : "digital"; // the Mac's sound isn't a MiniDisc
  try {
    const t = await api("/capture/transfers", {
      method: "POST",
      body: {
        source,
        input: d.input,
        rate: d.rate,
        equipment: d.input === "system:mac" || d.media !== "dat" ? "" : "DAT",
      },
    }); // the input says it
    state.transfers.unshift(t);
    state.open = t;
    state.step = "record";
    restorePlan(t);
    render();
  } catch (e) {
    toast(errorText(e), "bad");
  }
}

// ---- Record: the album meter, the sides, Record ---------------------------------------------------------------------------
const DB_MIN = -60;
const pos = (db) => `${Math.max(0, Math.min(100, (100 * (db - DB_MIN)) / -DB_MIN))}%`;
const fmtDb = (db) => (db <= -120 ? "−∞" : `${db > 0 ? "+" : db < 0 ? "−" : ""}${Math.abs(db).toFixed(1)}`);

function renderRecord(t) {
  els.meter = h("section.add-meter", { "aria-label": "Level" });
  els.go = h("div.send-go.add-go");
  const digital = DIGITAL.includes(t.source);
  const sides = t.sides.map((s) => {
    const [label, kind] = VERDICT[s.verdict] || ["", ""];
    return h(
      "tr",
      h("td", h("b", digital ? "Recording" : `Side ${s.name}`)),
      h("td.r.num", fmtTime(s.seconds)),
      h(
        "td",
        chip(label, kind, {
          dot: true,
          title: s.error || (s.xruns.length ? `At ${s.xruns.map(fmtTime).join(", ")}` : ""),
        }),
      ),
      h("td.num.muted.small", s.true_peak_db.length ? `${fmtDb(Math.max(...s.true_peak_db))} dB` : ""),
      h(
        "td.r",
        state.job ? null : h("button.link.small", { type: "button", onclick: () => record(s.name) }, "Record again"),
      ),
    );
  });
  const done = t.sides.filter((x) => x.stopped && x.frames);
  const listenTo =
    done.length && !state.job
      ? h(
          "section.add-listen",
          { "aria-label": "Play it back" },
          ...done.map((x) =>
            h(
              "div.row.add-listen-row",
              digital ? null : h("b.small", `Side ${x.name}`),
              h("audio", {
                controls: true,
                preload: "metadata",
                src: url(`/capture/transfers/${t.id}/sides/${x.name}/file`, { v: x.frames }),
              }),
            ),
          ),
        )
      : null;
  const out = [
    els.meter,
    t.sides.length
      ? h(
          "div.cd-tracks.add-sides",
          h(
            "table.grid.static.cd-table",
            h(
              "thead",
              h("tr", h("th", digital ? "" : "Side"), h("th.r", "Length"), h("th", ""), h("th", "Peak"), h("th", "")),
            ),
            h("tbody", ...sides),
          ),
        )
      : null,
    listenTo,
    els.go,
  ];
  setTimeout(renderLive);
  return out;
}

function meterBars(levels, album) {
  const lr = ["L", "R"];
  return h(
    "div.add-bars",
    ...[0, 1].map((c) => {
      const now = levels?.[c] ?? -120,
        top = album?.[c];
      return h(
        "div.add-bar",
        h("span.small.muted", lr[c]),
        h(
          "div.add-track",
          h("i", { class: now > -1 ? "over" : now > -6 ? "hot" : "", style: { width: pos(now) } }),
          top !== undefined ? h("b", { style: { left: pos(top) }, title: `Loudest ${fmtDb(top)} dB` }) : null,
        ),
        h("span.num.small.add-db", top !== undefined ? fmtDb(top) : ""),
      );
    }),
    h(
      "div.add-scale",
      ...[-60, -40, -20, -12, -6, 0].map((db) => h("span", { style: { left: pos(db) } }, db === 0 ? "0" : `−${-db}`)),
    ),
  );
}

function renderLive() {
  const t = state.open;
  if (!els.meter || !t || t === "new" || state.step !== "record") return;
  const live = state.live,
    job = state.job;
  const albumLevels = (job?.kind === "monitor" && live?.album) || t.levels || {};
  const loud = albumLevels.true_peak_db?.length ? albumLevels.true_peak_db : null;
  const digital = ["digital", "minidisc"].includes(t.source);
  const s = albumLevels.suggest_db;
  const advice = !loud
    ? h("span.muted", "Play it to see the level; a digital input is recorded as it arrives.")
    : digital
      ? h("span", "A digital input is recorded as it arrives.")
      : Math.abs(s) <= 1
        ? h("span", icon("check"), " The level is right.")
        : h(
            "span",
            h("b", `Turn the input ${s > 0 ? "up" : "down"} ${Math.abs(s).toFixed(1)} dB`),
            loud && Math.max(...loud) > -0.1 ? " (it clipped)" : "",
          );
  clear(
    els.meter,
    h(
      "div.section-head",
      h("h2", "Level"),
      h(
        "span.muted.small",
        loud ? `Loudest of the album so far · ${fmtTime(albumLevels.seconds || 0)} heard` : "Whole album",
      ),
    ),
    meterBars(job && live ? live.true_peak_db : null, loud),
    h(
      "div.row.small.add-advice",
      advice,
      h("span.grow"),
      job?.kind === "monitor"
        ? h("button.btn.secondary.sm", { type: "button", onclick: stop }, "Stop")
        : h(
            "button.btn.secondary.sm",
            { type: "button", disabled: !!job, onclick: checkLevels },
            icon("pulse"),
            "Check levels",
          ),
      loud && !job
        ? h(
            "button.link.small",
            { type: "button", title: "After changing the input gain", onclick: resetLevels },
            "Start over",
          )
        : null,
    ),
  );
  renderGo();
}

function renderGo() {
  const t = state.open;
  if (!els.go || !t || t === "new") return;
  const job = state.job,
    live = state.live;
  if (job?.kind === "record") {
    const marks = [
      live?.xruns ? chip(`Dropped audio ×${live.xruns}`, "bad", { dot: true }) : null,
      live?.clips ? chip(`Clipped ×${live.clips}`, "warn", { dot: true }) : null,
    ];
    const quiet =
      live?.heard && live.quiet
        ? `Silence ${Math.round(live.quiet)} s: stops at ${SILENCE_STOP} s`
        : live?.heard
          ? "Recording"
          : "Starts as soon as it hears sound";
    return clear(
      els.go,
      h("span.add-rec-dot"),
      h(
        "div.grow",
        h(
          "div",
          h(
            "b.num",
            live?.waiting || !live
              ? "Waiting for sound…"
              : `${DIGITAL.includes(t.source) ? "Recording" : `Side ${job.side}`} · ${fmtTime(live?.seconds || 0)}`,
          ),
        ),
        h("div.small.muted", quiet),
      ),
      h("span.row", ...marks),
      h("button.btn.secondary.lg", { type: "button", onclick: stop }, "Stop"),
    );
  }
  const next = nextSide(t);
  clear(
    els.go,
    h(
      "div.grow.small.muted",
      t.sides.length
        ? "Play it back above, then use it."
        : `Starts when it hears sound; stops after ${SILENCE_STOP} s of silence.`,
    ),
    DIGITAL.includes(t.source) && t.sides.length
      ? null // one recording: "Record again" above replaces it
      : h(
          "button.btn.lg" + (t.sides.length ? ".secondary" : ".primary"),
          { type: "button", disabled: !!job, onclick: () => record() },
          h("span.add-rec-dot"),
          DIGITAL.includes(t.source) ? "Record" : t.sides.length ? `Record side ${next}` : "Record",
        ),
    t.sides.some((x) => x.stopped)
      ? h(
          "button.btn.primary.lg",
          { type: "button", disabled: !!job, onclick: () => goStep("tracks") },
          "Use this recording",
        )
      : null,
  );
}

function nextSide(t) {
  const used = new Set(t.sides.map((s) => s.name));
  for (let n = 0; ; n++) {
    let s = "",
      i = n;
    for (;;) {
      s = String.fromCharCode(65 + (i % 26)) + s;
      i = Math.floor(i / 26) - 1;
      if (i < 0) break;
    }
    if (!used.has(s)) return s;
  }
}

async function record(side) {
  const t = state.open;
  try {
    const r = await api(`/capture/transfers/${t.id}/record`, { method: "POST", body: side ? { side } : {} });
    state.job = { id: r.job_id, kind: "record", side: r.side };
    state.live = null;
    renderLeft();
    renderRight();
  } catch (e) {
    toast(errorText(e), "bad");
  }
}

async function checkLevels() {
  try {
    const r = await api("/capture/monitor", { method: "POST", body: { transfer: state.open.id } });
    state.job = { id: r.job_id, kind: "monitor" };
    state.live = null;
    renderLive();
  } catch (e) {
    toast(errorText(e), "bad");
  }
}

async function resetLevels() {
  try {
    state.open = await api(`/capture/transfers/${state.open.id}/levels/reset`, { method: "POST" });
  } catch (e) {
    toast(errorText(e), "bad");
  }
  renderLive();
}

const stop = () => api("/capture/stop", { method: "POST" }).catch((e) => toast(errorText(e), "bad"));

async function jobEnded(job) {
  const was = state.job;
  state.job = null;
  state.live = null;
  if (job.state === "failed") toast(job.error, "bad", 8000);
  if (was.kind === "record" && job.state === "done") {
    const s = job.result?.side;
    if (s)
      toast(
        s.verdict === "ok"
          ? `${sideLabel(s.name)} recorded`
          : `${sideLabel(s.name)}: ${VERDICT[s.verdict][0].toLowerCase()}. Record it again?`,
        s.verdict === "ok" ? "good" : "bad",
        6000,
      );
    if (s && state.sides[s.name]) {
      // a take recorded again is read again, its start, end and splits found again
      const x = state.sides[s.name];
      delete x.waveform;
      delete x.trim;
      delete x.points;
      delete x.view;
    }
  }
  await refreshOpen();
  if (isShown() && state.source !== "cd") render();
}

// ---- Tracks: the release, the tags, the sides and their splits ---------------------------------------------------------
function restorePlan(t) {
  const p = t.plan || {};
  state.meta = p.meta || null;
  state.media = p.media ?? MEDIA[t.source] ?? "";
  state.release = p.release || null;
  state.lookup = null;
  state.fades = p.fades ?? true;
  state.sel = null;
  state.sides = {};
  for (const [name, s] of Object.entries(p.sides || {}))
    state.sides[name] = { points: s.points || [], titles: s.titles || [], trim: s.trim || null, spare: s.spare || [] };
}

let saveTimer = 0;
function savePlan() {
  const t = state.open;
  if (!t || t === "new" || state.job?.kind === "record") return;
  clearTimeout(saveTimer);
  saveTimer = setTimeout(() => {
    const sides = Object.fromEntries(
      Object.entries(state.sides).map(([k, s]) => [
        k,
        { points: s.points, titles: s.titles, trim: s.trim || null, spare: s.spare || [] },
      ]),
    );
    const plan = {
      step: state.step,
      meta: state.meta,
      media: state.media,
      release: state.release,
      fades: state.fades,
      sides,
    };
    const retitled = titleOf(t) !== titleOf({ ...t, plan });
    t.plan = plan;
    const listed = state.transfers.find((x) => x.id === t.id);
    if (listed) listed.plan = plan;
    if (retitled) renderLeft();
    api(`/capture/transfers/${t.id}/plan`, { method: "PUT", body: plan }).catch(() => {});
  }, 600);
}

async function loadSides() {
  const t = state.open;
  for (const s of t.sides.filter((x) => x.stopped)) {
    if (state.sides[s.name]?.waveform) continue;
    try {
      const got = await api(`/capture/transfers/${t.id}/sides/${s.name}`);
      const kept = state.sides[s.name];
      // split once its start, end and number of tracks are known
      state.sides[s.name] = {
        ...got,
        points: kept?.points ?? [],
        titles: kept?.titles ?? [],
        trim: kept?.trim ?? [...got.span],
        spare: kept?.spare ?? [],
      };
    } catch (e) {
      toast(errorText(e), "bad");
    }
  }
  if (!state.meta) state.meta = { albumartist: "", album: "", date: "" };
  numberTitles();
  if (!state.sel && sideNames().length) state.sel = { side: sideNames()[0], i: -1 };
  if (state.open === t && state.step !== "record") renderRight();
  destination();
}

/** Every segment of every side gets a title; new ones are numbered on. */
function numberTitles() {
  let n = 0;
  for (const name of sideNames()) {
    const s = state.sides[name];
    const count = s.points.length + 1;
    while (s.titles.length < count) s.titles.push(s.spare?.shift() || { title: "" }); // names from MusicBrainz not yet used
    if (s.titles.length > count) s.spare = [...s.titles.splice(count), ...(s.spare || [])];
    for (const x of s.titles) {
      n++;
      if (!x.title) x.title = `Track ${n}`;
    }
  }
}

const sideNames = () =>
  (state.open?.sides || []).filter((s) => s.stopped && state.sides[s.name]?.waveform).map((s) => s.name);

const firstTitle = () => {
  const n = sideNames()[0];
  return n ? state.sides[n].titles[0]?.title || "" : "";
};
const firstTrack = () => {
  const n = sideNames()[0];
  return n ? state.sides[n].titles[0] : null;
};
const numbered = (title) => /^Track \d+$/.test(title);
const VARIOUS = "Various Artists";

/** Album, single or track (Digital in). A single or a track is one song: each side is made one track again (Split at
 * the gaps still works). A single takes that song's title until its title is typed; a track keeps its own artist and
 * title, and goes on the end of the Various Artists album. */
async function setType(type) {
  const m = (state.meta ||= {});
  const was = m.releasetype || "album";
  if (type === was) return;
  if (type !== "album") {
    for (const name of sideNames()) {
      const s = state.sides[name];
      s.points = [];
      s.titles = s.titles.slice(0, 1);
    }
    numberTitles();
  }
  const song = firstTrack();
  if (type === "compilation") {
    if (song && !song.artist && m.albumartist && m.albumartist !== VARIOUS) song.artist = m.albumartist;
    m.albumartist = VARIOUS;
    m.album = VARIOUS;
    m.date = "";
  } else if (was === "compilation") {
    m.albumartist = song?.artist || "";
    if (song) song.artist = "";
    m.album = "";
  }
  m.releasetype = type === "album" ? "" : type;
  const first = firstTitle();
  if (type === "single" && !m.album?.trim() && first && !numbered(first)) m.album = first;
  savePlan();
  destination();
  renderRight();
}

function renderTracks(t) {
  const m = state.meta || {};
  const field = (label, key, attrs = {}) =>
    h(
      "label",
      label,
      h(
        "span.field",
        h("input", {
          value: m[key] || "",
          ...attrs,
          oninput: (e) => {
            m[key] = e.target.value;
            destination();
            savePlan();
          },
        }),
      ),
    );
  const type =
    DIGITAL.includes(t.source) && ["single", "compilation"].includes(m.releasetype) ? m.releasetype : "album";
  els.lookup = h("section.add-lookup", { "aria-label": "MusicBrainz" });
  els.fileGo = h("div.send-go.cd-go");
  if (type !== "compilation") renderLookup();
  const sideEls = sideNames().map((name) => renderSide(name));
  setTimeout(renderFileGo);
  const song = firstTrack() || {};
  const songField = (label, key) =>
    h(
      "label",
      label,
      h(
        "span.field",
        h("input", {
          value: song[key] || "",
          oninput: (e) => {
            song[key] = e.target.value;
            if (key === "title") {
              const box = document.querySelector(".cd-title");
              if (box) box.value = e.target.value;
            }
            renderFileGo();
            savePlan();
          },
        }),
      ),
    );
  const fields =
    type === "compilation"
      ? [songField("Track", "title"), songField("Artist", "artist")]
      : [
          field("Artist", "albumartist"),
          field(type === "single" ? "Single" : "Album", "album", { id: "add-title" }),
          field("Year", "date", { inputmode: "numeric" }),
          h(
            "label",
            "Format",
            h(
              "span.field",
              h("input", {
                value: state.media,
                placeholder: MEDIA[t.source] || "Digital Media",
                oninput: (e) => {
                  state.media = e.target.value;
                  savePlan();
                },
              }),
            ),
          ),
        ];
  const sides = sideEls.length
    ? sideEls
    : [
        h(
          "div.empty",
          h("span.spinner"),
          h("b", DIGITAL.includes(t.source) ? "Reading the recording…" : "Reading the sides…"),
        ),
      ];
  return [
    // the recording, its start, end and tracks first, then the album
    ...sides,
    type === "compilation" ? null : els.lookup,
    h(
      "section.cd-tags",
      { "aria-label": "Tags" },
      DIGITAL.includes(t.source)
        ? h(
            "div.row.add-type",
            h("span.small.muted", "This is"),
            h(
              "div.segmented",
              { role: "radiogroup", "aria-label": "Album, single or track" },
              ...TYPES.map(([k, label]) =>
                h(
                  "button" + (type === k ? ".on" : ""),
                  { type: "button", role: "radio", "aria-checked": String(type === k), onclick: () => setType(k) },
                  label,
                ),
              ),
            ),
            type === "compilation" ? h("span.small.muted", "Goes on the end of the Various Artists album.") : null,
          )
        : null,
      h("div.tag-fields.cd-fields.add-tags" + (type === "compilation" ? ".add-tags-va" : ""), ...fields),
    ),
    els.fileGo,
  ];
}

// ---- MusicBrainz ------------------------------------------------------------------------------------------------------------
function renderLookup() {
  if (!els.lookup) return;
  const m = state.meta || {},
    lk = state.lookup;
  els.code =
    els.code || h("input", { placeholder: "Barcode or catalogue no.", "aria-label": "Barcode or catalogue number" });
  const rows = (lk?.matches || []).slice(0, 8).map((r) =>
    h(
      "label.format-row.cd-match" + (state.release?.release?.release_id === r.release_id ? ".on" : ""),
      h("input", {
        type: "radio",
        name: "add-release",
        checked: state.release?.release?.release_id === r.release_id,
        onchange: () => chooseRelease(r),
      }),
      h(
        "span.format-main",
        h("b", r.title),
        h("span", [r.artist, r.date, r.country].filter(Boolean).join(" · ")),
        h("span", [r.label, r.catalog, r.formats].filter(Boolean).join(" · ")),
      ),
      r.type === "single" && DIGITAL.includes(state.open.source) ? chip("Single") : null,
      r.fits ? chip(KIND[state.open.source] || "Format", "good", { title: "The same format as this recording" }) : null,
    ),
  );
  clear(
    els.lookup,
    h(
      "div.section-head",
      h("h2", "MusicBrainz"),
      state.release
        ? h("span.muted.small", "Tags and track times from ", h("b", state.release.release.title))
        : h("span.muted.small", "Its track times show beside yours"),
    ),
    h(
      "div.row.add-find",
      h(
        "span.field.grow",
        icon("search"),
        h("input", {
          value: m.albumartist || "",
          placeholder: "Artist",
          "aria-label": "Artist",
          oninput: (e) => {
            (state.meta ||= {}).albumartist = e.target.value;
          },
        }),
      ),
      h(
        "span.field.grow",
        h("input", {
          value: m.album || "",
          placeholder: "Album or single",
          "aria-label": "Album or single",
          oninput: (e) => {
            (state.meta ||= {}).album = e.target.value;
          },
        }),
      ),
      h("span.field.add-code", els.code),
      h(
        "button.btn.secondary",
        { type: "button", disabled: state.looking, onclick: lookUp },
        state.looking ? h("span.spinner") : null,
        "Look up",
      ),
    ),
    lk?.error ? h("p.small.cd-error", `MusicBrainz didn't answer: ${lk.error}`) : null,
    lk && !lk.matches.length && !lk.error ? h("p.small.muted", "Nothing found. Type the tags below.") : null,
    rows.length ? h("div.add-matches", ...rows) : null,
  );
}

async function lookUp() {
  const m = state.meta || {};
  state.looking = true;
  renderLookup();
  try {
    const { job_id } = await api(`/capture/transfers/${state.open.id}/releases`, {
      method: "POST",
      body: { artist: m.albumartist || "", album: m.album || "", code: els.code.value || "" },
    });
    state.lookup = await waitJob(job_id);
  } catch (e) {
    state.lookup = { matches: [], error: errorText(e) };
  }
  state.looking = false;
  renderLookup();
}

async function chooseRelease(r) {
  try {
    const { job_id } = await api(`/capture/transfers/${state.open.id}/release`, {
      method: "POST",
      body: { release_id: r.release_id },
    });
    const plan = await waitJob(job_id);
    const { tracks, ...album } = plan.meta;
    if (!DIGITAL.includes(state.open.source)) album.releasetype = ""; // singles are a Digital in choice
    state.meta = album;
    state.release = { release: plan.release, sides: plan.sides };
    const names = sideNames(),
      digital = DIGITAL.includes(state.open.source);
    if (!digital) state.media = plan.media || state.media; // a digital recording keeps its own format
    const bySource = Object.fromEntries(tracks.map((x) => [x.source, x]));
    // a digital recording is one take of the whole album: every track, whatever sides the release had
    const groups =
      plan.sides.length && !digital ? plan.sides : [{ name: names[0], tracks: tracks.map((x) => x.source) }];
    for (const g of groups) {
      // the names and lengths only: the splits are the user's, to compare with
      const s = state.sides[g.name];
      if (!s) continue;
      s.titles = g.tracks
        .map((k) => bySource[k])
        .filter(Boolean)
        .map(({ source, ...rest }) => rest);
      s.spare = [];
    }
    const missing = digital ? [] : plan.sides.filter((g) => !state.sides[g.name]).map((g) => g.name);
    if (missing.length)
      toast(
        `The release also has side ${missing.join(", ")}: record ${missing.length === 1 ? "it" : "them"} too`,
        "warn",
        7000,
      );
    numberTitles();
    savePlan();
    renderRight();
    destination();
  } catch (e) {
    toast(errorText(e), "bad");
  }
}

// ---- a side: waveform, splits, tracks -------------------------------------------------------------------------------------
// The tracks run one into the next: the side's own start and end (s.trim, from where its music is until moved), with
// the split points between. One row is chosen at a time (state.sel; i -1 is the whole recording): its start (green)
// and end (red) are handles on the waveform, and moving one moves the track either side of it too. The waveform zooms
// (the buttons, or pinch / Ctrl and the wheel) and scrolls sideways when zoomed.
const MIN_VIEW = 2; // seconds across the waveform at the most zoomed in
const isSel = (name, i) => state.sel?.side === name && state.sel?.i === i;
const sideLabel = (name) => (DIGITAL.includes(state.open?.source) ? "Recording" : `Side ${name}`);

/** [start, split…, end] of a side, in order. */
function cutsOf(s) {
  const [a, b] = s.trim || s.span;
  return [a, ...[...s.points].filter((p) => p > a && p < b).sort((x, y) => x - y), b];
}

function segmentsOf(s) {
  const c = cutsOf(s);
  return c.slice(0, -1).map((a, i) => [a, c[i + 1]]);
}

/** Move cut `j` (0 the start, the last one the end, a split between) to `at`, keeping 0.3 s from its neighbours. */
function moveCut(s, j, at) {
  const c = cutsOf(s),
    last = c.length - 1;
  const lo = j > 0 ? c[j - 1] + 0.3 : 0,
    hi = j < last ? c[j + 1] - 0.3 : s.seconds;
  const v = Math.round(Math.max(lo, Math.min(hi, at)) * 1000) / 1000;
  if (j === 0) s.trim = [v, c[last]];
  else if (j === last) s.trim = [c[0], v];
  else {
    s.points = c.slice(1, -1);
    s.points[j - 1] = v;
  }
}

/** The cuts a chosen row's handles hold: [start, end] (the whole recording: the first and last). */
function handlesOf(s, i) {
  const last = cutsOf(s).length - 1;
  return i < 0 ? [0, last] : [i, i + 1];
}

function selectTrack(name, i) {
  state.sel = { side: name, i };
  const s = state.sides[name],
    c = cutsOf(s),
    [ja, jb] = handlesOf(s, i),
    span = s.view ? s.view[1] - s.view[0] : s.seconds;
  if (span < s.seconds && (c[ja] < s.view[0] || c[ja] > s.view[1])) {
    // zoomed in: bring the start into view
    const v0 = Math.max(0, Math.min(s.seconds - span, c[ja] - span * 0.05));
    s.view = [v0, v0 + span];
  }
  for (const k of sideNames()) redrawSide(k);
}

function renderSide(name) {
  const s = state.sides[name];
  s.view ||= [0, s.seconds];
  const canvas = h("canvas.add-wave", {
    title:
      "Click a track to choose it · drag its green start and red end · double-click to add a split · pinch to zoom",
    "aria-label": sideLabel(name),
  });
  const box = h("div.add-wavebox", canvas);
  const scroll = h("input.add-wave-scroll", {
    type: "range",
    min: 0,
    max: 1000,
    step: 1,
    "aria-label": `Scroll ${sideLabel(name)}`,
    oninput: (e) => {
      const span = s.view[1] - s.view[0],
        v0 = (e.target.value / 1000) * (s.seconds - span);
      s.view = [v0, v0 + span];
      paint();
    },
  });
  const zoom = (f, at) => {
    const span = s.view[1] - s.view[0],
      next = Math.max(MIN_VIEW, Math.min(s.seconds, span * f));
    const c = at ?? (s.view[0] + s.view[1]) / 2,
      k = (c - s.view[0]) / span;
    const v0 = Math.max(0, Math.min(s.seconds - next, c - k * next));
    s.view = [v0, v0 + next];
    paint();
  };
  const toTrack = () => {
    const c = cutsOf(s),
      [ja, jb] = handlesOf(s, state.sel?.side === name ? state.sel.i : -1),
      a = c[ja],
      b = c[jb],
      pad = Math.max(0.5, (b - a) * 0.04);
    s.view = [Math.max(0, a - pad), Math.min(s.seconds, b + pad)];
    paint();
  };
  const named = s.titles.length + (s.spare?.length || 0); // MusicBrainz's tracks, when found before splitting
  const count = h("input.add-count", {
    type: "number",
    min: 1,
    max: 99,
    value: s.points.length ? s.points.length + 1 : Math.max(1, named),
    "aria-label": "Number of tracks",
  });
  const c0 = cutsOf(s);
  const duration = h("input.add-duration.num", {
    value: fmtClock(c0[c0.length - 1] - c0[0]),
    "aria-label": "Duration",
    title: "The album's or the track's length: the end is set from the start",
    onkeydown: (e) => {
      if (e.key === "Enter") e.target.blur();
    },
    onchange: (e) => {
      const want = parseClock(e.target.value),
        c = cutsOf(s);
      if (Number.isFinite(want) && want > 1) {
        const end = Math.min(s.seconds, c[0] + want);
        s.points = c.slice(1, -1).filter((p) => p < end - 0.3);
        s.trim = [c[0], end];
        numberTitles();
        state.sel = { side: name, i: -1 };
        savePlan();
      }
      const n = cutsOf(s);
      e.target.value = fmtClock(n[n.length - 1] - n[0]);
      s.repaint();
    },
  });
  const table = h("tbody"),
    head = h("thead");
  const block = h(
    "section.add-side",
    { "aria-label": sideLabel(name) },
    h(
      "div.section-head",
      h("h2", sideLabel(name)),
      h(
        "span.row.small.muted",
        fmtTime(s.seconds),
        h(
          "span.row.add-zoom",
          h(
            "button.btn.ghost.sm.icon-only",
            { type: "button", title: "Zoom out", "aria-label": "Zoom out", onclick: () => zoom(2) },
            icon("minus"),
          ),
          h(
            "button.btn.ghost.sm.icon-only",
            { type: "button", title: "Zoom in", "aria-label": "Zoom in", onclick: () => zoom(0.5) },
            icon("plus"),
          ),
          h("button.link.small", { type: "button", onclick: toTrack }, "Zoom to the chosen"),
          h(
            "button.link.small",
            {
              type: "button",
              onclick: () => {
                s.view = [0, s.seconds];
                paint();
              },
            },
            "Whole",
          ),
        ),
      ),
    ),
    box,
    scroll,
    h(
      "div.row.small.add-split",
      h("label.row", "Duration", duration),
      ["single", "compilation"].includes(state.meta?.releasetype)
        ? null
        : [
            h("label.row", count, "tracks"),
            h(
              "button.btn.secondary.sm",
              { type: "button", onclick: () => splitInto(name, Number(count.value)) },
              "Split",
            ),
          ],
    ),
    h("div.cd-tracks.add-side-tracks", h("table.grid.static.cd-table", head, table)),
  );
  const paint = () => {
    drawWave(canvas, s, name);
    const span = s.view[1] - s.view[0];
    scroll.hidden = span >= s.seconds - 0.01;
    scroll.value = String(span >= s.seconds ? 0 : Math.round((1000 * s.view[0]) / (s.seconds - span)));
  };
  s.repaint = () => {
    paint();
    fillTable(name, table, head);
  };
  wireWave(canvas, name, paint, zoom);
  requestAnimationFrame(s.repaint);
  new ResizeObserver(paint).observe(box);
  return block;
}

function trackNumberBefore(name) {
  let n = 0;
  for (const k of sideNames()) {
    if (k === name) break;
    n += state.sides[k].points.length + 1;
  }
  return n;
}

/** "3:25", "3:25.5", "205" (seconds) or "1:02:03" as seconds; NaN when it isn't a time. */
function parseClock(text) {
  const parts = String(text)
    .trim()
    .split(":")
    .map((x) => (x.trim() === "" ? NaN : Number(x)));
  if (!parts.length || parts.length > 3 || parts.some((x) => !Number.isFinite(x) || x < 0)) return NaN;
  return parts.reduce((t, x) => t * 60 + x, 0);
}

function fillTable(name, tbody, thead) {
  const s = state.sides[name],
    first = trackNumberBefore(name),
    c = cutsOf(s),
    segs = segmentsOf(s);
  const mb = s.titles.some((x) => x?.length); // a MusicBrainz album was chosen: its lengths, to compare
  clear(
    thead,
    h(
      "tr",
      h("th", "#"),
      h("th", "Title"),
      h("th.r", "Start"),
      h("th.r", "End"),
      h("th.r", "Length"),
      mb
        ? h(
            "th.r.add-mb",
            { title: "The track's length on MusicBrainz, and how far this one is from it" },
            "MusicBrainz",
            segs.length > 1
              ? h(
                  "button.link.small.add-mb-use",
                  {
                    type: "button",
                    title: "Split the tracks by MusicBrainz's lengths, fitted between the start and end",
                    onclick: () => splitByLengths(name),
                  },
                  "Use",
                )
              : null,
          )
        : null,
      h("th", ""),
    ),
  );
  const versus = (i, len) => {
    const want = s.titles[i]?.length;
    if (!want) return h("td.r.add-mb", "");
    const d = len - want,
      off =
        Math.abs(d) < 0.5
          ? ""
          : `${d > 0 ? "+" : "−"}${Math.abs(d) < 60 ? `${Math.abs(d).toFixed(1)} s` : fmtTime(Math.abs(d))}`;
    return h(
      "td.r.num.add-mb",
      fmtTime(want),
      " ",
      h("span" + (Math.abs(d) <= 2 ? ".add-close" : ".add-off"), off || "✓"),
    );
  };
  const timeCell = (cls, title, j, at) =>
    h(
      "td.r.num",
      h(
        "button.link.num." + cls,
        {
          type: "button",
          title,
          onclick: (e) => {
            e.stopPropagation();
            listen(name, at);
          },
        },
        // the start and the end told apart by a glyph, not green and red
        cls === "add-at-start" ? "▶ " : "◀ ",
        fmtClock(c[j]),
      ),
    );
  const whole = h(
    "tr.add-whole" + (isSel(name, -1) ? ".selected" : ""),
    { onclick: () => selectTrack(name, -1) },
    h("td.num", ""),
    h("td", h("span.muted", DIGITAL.includes(state.open.source) ? "The whole recording" : "The whole side")),
    timeCell("add-at-start", "Listen from the start", 0, c[0]),
    timeCell("add-at-end", "Listen to the end", c.length - 1, Math.max(0, c[c.length - 1] - 5)),
    h("td.r.num", fmtTime(c[c.length - 1] - c[0])),
    mb ? h("td.r.add-mb", "") : null,
    h("td", ""),
  );
  clear(
    tbody,
    whole,
    ...segs.map(([a, b], i) =>
      h(
        "tr" + (isSel(name, i) ? ".selected" : ""),
        {
          onclick: (e) => {
            if (!e.target.closest("input, button")) selectTrack(name, i);
          },
        },
        h("td.num", first + i + 1),
        h(
          "td",
          h("input.cd-title", {
            value: s.titles[i]?.title || "",
            "aria-label": `Title of track ${first + i + 1}`,
            onfocus: () => {
              if (!isSel(name, i)) selectTrack(name, i);
            },
            oninput: (e) => {
              const m = state.meta || {},
                was = s.titles[i].title;
              s.titles[i].title = e.target.value;
              if (m.releasetype === "single" && first + i === 0 && (!m.album || m.album === was)) {
                // the single's title follows its first track
                m.album = e.target.value;
                const box = document.getElementById("add-title");
                if (box) box.value = m.album;
                destination();
              }
              savePlan();
            },
          }),
        ),
        timeCell("add-at-start", "Listen from the start", i, a),
        timeCell("add-at-end", "Listen to the end", i + 1, Math.max(0, b - 5)),
        h(
          "td.r",
          h("input.add-length.num", {
            value: fmtTime(b - a),
            "aria-label": `Length of track ${first + i + 1}`,
            title: "Type the length: its end moves, and the next track starts there",
            onfocus: () => {
              if (!isSel(name, i)) selectTrack(name, i);
            },
            onkeydown: (e) => {
              if (e.key === "Enter") e.target.blur();
            },
            onchange: (e) => {
              const want = parseClock(e.target.value);
              if (Number.isFinite(want) && want > 0.3) {
                moveCut(s, i + 1, a + want);
                savePlan();
              }
              s.repaint();
            },
          }),
        ),
        mb ? versus(i, b - a) : null,
        h(
          "td.r",
          i < segs.length - 1
            ? h(
                "button.link.small",
                { type: "button", title: "Join this track and the next", onclick: () => removePoint(name, i) },
                "Join",
              )
            : null,
        ),
      ),
    ),
  );
}

async function splitByLengths(name) {
  try {
    const s = state.sides[name],
      c = cutsOf(s),
      lengths = s.titles.map((x) => x?.length || null);
    s.points = (
      await api(`/capture/transfers/${state.open.id}/sides/${name}/split`, {
        method: "POST",
        body: { lengths, span: [c[0], c[c.length - 1]] },
      })
    ).points;
    numberTitles();
    savePlan();
    renderRight();
  } catch (e) {
    toast(errorText(e), "bad");
  }
}

/** Split the side between its start and end: into `count` tracks, or at its gaps. */
async function splitInto(name, count) {
  try {
    const s = state.sides[name],
      c = cutsOf(s);
    const body = { span: [c[0], c[c.length - 1]], ...(count ? { count } : {}) };
    s.points = (await api(`/capture/transfers/${state.open.id}/sides/${name}/split`, { method: "POST", body })).points;
    numberTitles();
    state.sel = { side: name, i: 0 };
    savePlan();
    renderRight();
  } catch (e) {
    toast(errorText(e), "bad");
  }
}

function removePoint(name, i) {
  const s = state.sides[name];
  s.points = cutsOf(s).slice(1, -1);
  s.points.splice(i, 1);
  s.titles.splice(i + 1, 1);
  numberTitles();
  savePlan();
  renderRight();
}

function addPoint(name, at) {
  const s = state.sides[name],
    c = cutsOf(s);
  if (at <= c[0] + 0.3 || at >= c[c.length - 1] - 0.3) return;
  s.points = c.slice(1, -1);
  const i = s.points.findIndex((p) => p > at);
  const k = i < 0 ? s.points.length : i;
  s.points.splice(k, 0, at);
  s.titles.splice(k + 1, 0, { title: "" });
  numberTitles();
  savePlan();
  renderRight();
}

const WAVE_H = 120;
function drawWave(canvas, s, name) {
  const w = canvas.clientWidth,
    H = canvas.clientHeight || WAVE_H,
    dpr = window.devicePixelRatio || 1;
  if (!w) return;
  canvas.width = w * dpr;
  canvas.height = H * dpr;
  const g = canvas.getContext("2d");
  g.scale(dpr, dpr);
  const css = getComputedStyle(document.documentElement),
    col = (k) => css.getPropertyValue(k).trim();
  const ink = col("--text-2"),
    soft = col("--border"),
    mark = col("--primary"),
    tint = col("--primary-tint-2"),
    green = col("--green"),
    red = col("--red");
  const [v0, v1] = s.view || [0, s.seconds],
    span = v1 - v0;
  const wave = s.waveform,
    per = wave.length / s.seconds,
    x = (sec) => ((sec - v0) / span) * w;
  const c = cutsOf(s),
    sel = state.sel?.side === name ? state.sel.i : null;
  const [ja, jb] = sel === null ? [null, null] : handlesOf(s, sel);
  if (sel !== null && sel >= 0) {
    g.fillStyle = tint;
    g.fillRect(x(c[ja]), 0, x(c[jb]) - x(c[ja]), H);
  }
  const mid = H / 2,
    first = c[0],
    last = c[c.length - 1];
  for (let i = 0; i < w; i++) {
    const t0 = v0 + (i / w) * span,
      t1 = v0 + ((i + 1) / w) * span;
    const a = Math.floor(t0 * per),
      b = Math.max(a + 1, Math.ceil(t1 * per));
    let v = 0;
    for (let j = a; j < b && j < wave.length; j++) if (wave[j] > v) v = wave[j];
    const t = (t0 + t1) / 2;
    g.fillStyle = t < first || t > last ? soft : ink;
    const hgt = Math.max(1, Math.sqrt(v) * (mid - 8));
    g.fillRect(i, mid - hgt, 1, hgt * 2);
  }
  g.fillStyle = mark;
  for (const p of c.slice(1, -1)) {
    g.fillRect(Math.round(x(p)) - 1, 0, 2, H);
    g.beginPath();
    g.arc(x(p), 6, 5, 0, Math.PI * 2);
    g.fill();
  }
  if (sel !== null) {
    const flag = (sec, colour, right) => {
      // a line with a grip at the bottom, pointing into the track
      const px = Math.round(x(sec));
      g.fillStyle = colour;
      g.fillRect(px - 1, 0, 2, H);
      g.beginPath();
      g.moveTo(px, H - 18);
      g.lineTo(px + (right ? 12 : -12), H - 11);
      g.lineTo(px, H - 4);
      g.closePath();
      g.fill();
    };
    flag(c[ja], green, true);
    flag(c[jb], red, false);
  }
  if (s.playhead !== undefined) {
    g.fillStyle = ink;
    g.fillRect(Math.round(x(s.playhead)), 0, 1.5, H);
  }
}

function wireWave(canvas, name, paint, zoom) {
  const s = state.sides[name];
  const at = (e) => {
    const r = canvas.getBoundingClientRect(),
      [v0, v1] = s.view;
    return v0 + ((e.clientX - r.left) / r.width) * (v1 - v0);
  };
  const px = (e, sec) => {
    const r = canvas.getBoundingClientRect(),
      [v0, v1] = s.view;
    return ((sec - v0) / (v1 - v0)) * r.width + r.left - e.clientX;
  };
  // the cut under the pointer: the chosen row's handles first, then any split
  const grab = (e) => {
    const c = cutsOf(s);
    if (state.sel?.side === name) for (const j of handlesOf(s, state.sel.i)) if (Math.abs(px(e, c[j])) < 8) return j;
    let best = -1,
      d = 7;
    c.forEach((p, j) => {
      if (j > 0 && j < c.length - 1) {
        const dd = Math.abs(px(e, p));
        if (dd < d) {
          d = dd;
          best = j;
        }
      }
    });
    return best >= 0 ? best : null;
  };
  const trackAt = (sec) => {
    const segs = segmentsOf(s),
      i = segs.findIndex(([a, b]) => sec >= a && sec < b);
    return i < 0 ? -1 : i;
  };
  let drag = null,
    moved = false;
  canvas.addEventListener("mousemove", (e) => {
    if (drag === null) canvas.style.cursor = grab(e) !== null ? "ew-resize" : "pointer";
  });
  canvas.addEventListener("mousedown", (e) => {
    drag = grab(e);
    moved = false;
  });
  window.addEventListener("mousemove", (e) => {
    if (drag === null) return;
    moved = true;
    moveCut(s, drag, at(e));
    s.repaint();
  });
  window.addEventListener("mouseup", () => {
    if (drag === null) return;
    const j = drag,
      c = cutsOf(s);
    drag = null;
    if (!moved) return;
    savePlan();
    if (j === c.length - 1) listen(name, Math.max(0, c[j] - 5), 5);
    else listen(name, Math.max(0, c[j] - (j === 0 ? 0 : 3)), 6);
  });
  canvas.addEventListener("click", (e) => {
    if (!moved && grab(e) === null) selectTrack(name, trackAt(at(e)));
    moved = false;
  });
  canvas.addEventListener("dblclick", (e) => {
    if (grab(e) === null) addPoint(name, Math.round(at(e) * 1000) / 1000);
  });
  canvas.addEventListener(
    "wheel",
    (e) => {
      if (e.ctrlKey || e.metaKey) {
        e.preventDefault();
        zoom(Math.exp(e.deltaY * 0.01), at(e));
        return;
      } // a pinch arrives as Ctrl and the wheel
      const sideways = Math.abs(e.deltaX) > Math.abs(e.deltaY) ? e.deltaX : e.shiftKey ? e.deltaY : 0;
      const span = s.view[1] - s.view[0];
      if (!sideways || span >= s.seconds) return;
      e.preventDefault();
      const v0 = Math.max(0, Math.min(s.seconds - span, s.view[0] + (sideways / canvas.clientWidth) * span));
      s.view = [v0, v0 + span];
      paint();
    },
    { passive: false },
  );
}

let player = null;
function listen(name, start, seconds = 8) {
  if (player) {
    player.pause();
    player = null;
  }
  const s = state.sides[name];
  player = new Audio(
    url(`/capture/transfers/${state.open.id}/sides/${name}/audio`, { start: start.toFixed(3), seconds }),
  );
  const a = player;
  a.addEventListener("timeupdate", () => {
    s.playhead = start + a.currentTime;
    redraw(name);
  });
  a.addEventListener("ended", () => {
    delete s.playhead;
    redraw(name);
  });
  a.play().catch(() => {});
}

function redraw(name) {
  const c = right.querySelector(`section.add-side[aria-label="${sideLabel(name)}"] canvas`);
  if (c) drawWave(c, state.sides[name], name);
}

function redrawSide(name) {
  state.sides[name]?.repaint?.();
}

// ---- Add to library -------------------------------------------------------------------------------------------------------
// asked again when flacmn comes back to the front: the library's drive may have been plugged in meanwhile
window.addEventListener("focus", () => {
  if (isShown() && state.open?.id && state.step !== "record") destination();
});
let destTimer = 0;
function destination() {
  clearTimeout(destTimer);
  destTimer = setTimeout(async () => {
    try {
      state.dest = await api("/capture/destination", { method: "POST", body: { meta: { ...state.meta, tracks: [] } } });
    } catch (e) {
      state.dest = { error: errorText(e) };
    } // e.g. the library's drive isn't connected
    renderFileGo();
  }, 250);
}

function renderFileGo() {
  if (!els.fileGo || state.step === "record") return;
  const t = state.open,
    d = state.dest;
  if (t.filed?.folder && !state.filing) {
    return clear(
      els.fileGo,
      h(
        "div.finding.good.grow",
        icon("check"),
        h("div.grow", h("b", "In your library"), h("div.small", t.filed.folder)),
      ),
      h("button.btn.secondary", { type: "button", onclick: fileAlbum }, "Add again"),
    );
  }
  if (state.filing) {
    return clear(
      els.fileGo,
      h(
        "div.grow",
        h("div.small", state.filing.text),
        h("div.progress.busy", h("i", { style: { width: `${state.filing.pct}%` } })),
      ),
    );
  }
  const collection = state.meta?.releasetype === "compilation",
    songArtist = firstTrack()?.artist?.trim();
  const where =
    d?.error && /does not exist|connected/.test(d.error)
      ? h("span.cd-error", d.error)
      : collection && d?.folder
        ? songArtist
          ? h(
              "span",
              `Added as track ${d.next} of `,
              h("b", d.folder),
              d.exists ? null : h("span.muted", " (a new collection)"),
            )
          : h("span.muted", "Type the track's artist")
        : d?.folder
          ? h("span", "Saved to ", h("b", d.folder), d.exists ? h("span.muted", " (beside what is there)") : null)
          : h(
              "span.muted",
              (state.meta?.albumartist?.trim() && state.meta?.album?.trim() && d?.error) ||
                (collection
                  ? "Type the track's name"
                  : state.meta?.releasetype === "single"
                    ? "Type the artist and the single's title"
                    : "Type the artist and album"),
            );
  clear(
    els.fileGo,
    h("div.grow.small", where),
    h(
      "label.row.small.add-fades",
      { title: "A short fade where the needle lands and into the run-out" },
      h("input", {
        type: "checkbox",
        checked: state.fades,
        onchange: (e) => {
          state.fades = e.target.checked;
          savePlan();
        },
      }),
      DIGITAL.includes(t.source) ? "Fade in and out" : "Fade the ends of each side",
    ),
    h(
      "button.btn.primary.lg",
      {
        type: "button",
        disabled: !d?.folder || !sideNames().length || (collection && !songArtist),
        onclick: fileAlbum,
      },
      icon("download"),
      collection ? "Add to Various Artists" : "Add to library",
    ),
  );
}

async function fileAlbum() {
  const t = state.open,
    tracks = [],
    cuts = [];
  let disc = 1,
    n = 0;
  for (const name of sideNames()) {
    const s = state.sides[name];
    segmentsOf(s).forEach(([a, b], i) => {
      const x = s.titles[i] || {};
      if (x.disc && x.disc !== disc) {
        disc = x.disc;
        n = 0;
      }
      const source = `t${String(tracks.length + 1).padStart(2, "0")}`;
      tracks.push({
        source,
        title: x.title || `Track ${tracks.length + 1}`,
        track: ++n,
        disc,
        artist: x.artist || "",
        length: Math.round((b - a) * 100) / 100,
        mb_track_id: x.mb_track_id || "",
        mb_recording_id: x.mb_recording_id || "",
      });
      cuts.push({ source, side: name, start: a, end: b });
    });
  }
  state.filing = { text: "Starting…", pct: 0 };
  renderFileGo();
  try {
    const { job_id } = await api(`/capture/transfers/${t.id}/file`, {
      method: "POST",
      body: {
        meta: { ...state.meta, tracks },
        cuts,
        media: state.media,
        release: state.release?.release || null,
        fades: state.fades,
      },
    });
    const out = await waitJob(job_id, (e) => {
      if (e.stage === "file")
        state.filing = {
          text: e.step === "tags" ? "Tagging…" : `Saving ${e.index} of ${e.total}: ${e.title}`,
          pct: 40 + (55 * e.index) / e.total,
        };
      renderFileGo();
    });
    toast(`Added to your library: ${out.folder}`, "good", 7000);
  } catch (e) {
    toast(`Not added: ${errorText(e)}`, "bad", 8000);
  }
  state.filing = null;
  await refreshOpen();
  renderLeft();
  renderFileGo();
}
