// Tune your room: the phone's Tune your room (flacmn-mobile lib/app/room_screen.dart), with a microphone on this
// computer listening. A paired flacmn deck plays a rising tone at five spots around the seat, the microphone records
// each, and the deck works out cuts for the bass the room makes too loud (only below 300 Hz, only down). When the deck
// keeps a correction, this opens on it: on or off, its curves, cuts and room report, with Switch it on/off, Measure
// again and Remove room correction. The server's side is libmn/room.py; the deck's, flacmn-pi piplayer/room/service.py.

import { api } from "./api.js";
import { h, clear, toast, errorText } from "./ui.js";
import { playingPath, toggle } from "./player.js";

let dlg = null,
  body = null;
let decks = [],
  deck = null; // the paired decks, and the one being tuned
let mics = null; // { mics, error, mic, calibrations }
let form = { mic: "", calibration: "" };
let step = "loading"; // loading | kept | intro | quiet | position | measuring | working | result
let kept = null,
  result = null,
  session = null,
  done = 0,
  applied = false;
let problem = "",
  message = "";
let unavailable = false; // the Deck's room service isn't answering: Start stays off

// where to put the microphone at each position: the seat first, then about 30 cm around it (as the phone's spots)
const SPOTS = [
  "Put the microphone where your head is when you sit and listen, at ear height.",
  "Move it about 30 cm to your left.",
  "Now about 30 cm to your right of where your head was.",
  "About 30 cm in front of where your head was.",
  "About 30 cm behind where your head was.",
  "About 30 cm higher, above where your head was.",
  "About 30 cm lower, at chest height.",
  "Back at ear height, a little to the left.",
  "Back at ear height, a little to the right.",
];

const deckName = () => (deck?.name || "Deck").split(" on ")[0] || "Deck";

/** Paired decks, for Settings: Tune your room shows only once there is one. */
export async function pairedDecks() {
  try {
    return (await api("/room/decks")).decks || [];
  } catch {
    return [];
  }
}

export async function openRoom() {
  if (!dlg) {
    body = h("div.deck-body.room-body");
    dlg = h(
      "dialog.tag-dialog.deck-dialog.room-dialog",
      { "aria-label": "Tune your room" },
      h(
        "div.dialog-head",
        h("h2.grow", "Tune your room"),
        h(
          "button.btn.ghost.sm",
          {
            type: "button",
            onclick: () => {
              if (!busy()) dlg.close();
            },
          },
          "Close",
        ),
      ),
      body,
    );
    dlg.addEventListener("cancel", (e) => {
      if (busy()) e.preventDefault();
    });
    document.body.append(dlg);
  }
  if (!dlg.open) dlg.showModal();
  if (busy()) return render();
  problem = message = "";
  step = "loading";
  render();
  decks = await pairedDecks();
  if (!decks.some((d) => d.id === deck?.id)) deck = decks[0] || null;
  if (!deck) {
    step = "intro";
    problem = "Pair with a Deck first, in Send Music › Deck.";
    return render();
  }
  await look();
}

const busy = () => ["quiet", "measuring", "working"].includes(step);

async function look() {
  step = "loading";
  render();
  try {
    const cur = await api(`/room/${encodeURIComponent(deck.id)}/current`);
    kept = cur.saved ? cur : null;
    step = kept ? "kept" : "intro";
    unavailable = false;
  } catch (e) {
    step = "intro";
    problem = errorText(e);
    unavailable = /unavailable/i.test(problem);
  }
  if (step === "intro") await loadMics();
  render();
}

async function loadMics() {
  try {
    mics = await api("/room/mics");
  } catch (e) {
    mics = { mics: [], error: errorText(e), calibrations: {} };
  }
  const names = mics.mics.map((m) => m.name);
  if (!names.includes(form.mic)) form.mic = names.includes(mics.mic) ? mics.mic : names[0] || "";
  form.calibration = mics.calibrations?.[form.mic] || "";
}

function fail(e) {
  problem = errorText(e);
}

async function begin() {
  problem = message = "";
  if (!mics) await loadMics();
  if (!form.mic) {
    problem = "Connect a microphone, or choose one.";
    step = "intro";
    return render();
  }
  if (playingPath()) toggle(); // music playing here would be measured too
  step = "quiet";
  done = 0;
  result = null;
  applied = false;
  render();
  try {
    session = await api(`/room/${encodeURIComponent(deck.id)}/start`, {
      method: "POST",
      body: { mic: form.mic, calibration: form.calibration },
    });
    message = `The room is quiet enough (${Math.round(session.noise_db)} dB).`;
    step = "position";
  } catch (e) {
    step = "intro";
    fail(e);
  }
  render();
}

async function measure() {
  problem = message = "";
  step = "measuring";
  render();
  try {
    const got = await api("/room/measure", { method: "POST" });
    done = got.position;
    if (got.complete) return finish();
    step = "position";
  } catch (e) {
    step = "position"; // that position can be measured again
    fail(e);
  }
  render();
}

async function finish() {
  step = "working";
  render();
  try {
    result = await api("/room/result");
    step = "result";
  } catch (e) {
    step = "position";
    fail(e);
  }
  render();
}

async function switchTo(action) {
  problem = message = "";
  try {
    const r = await api(`/room/${encodeURIComponent(deck.id)}/${action}`, { method: "POST" });
    if (action === "apply") {
      applied = !!r.applied;
      message = r.message || "";
    } else if (action === "off" && step === "result") {
      applied = false;
      message = r.message || "";
    } else if (kept && (action === "on" || action === "off")) kept = { ...kept, on: action === "on" };
  } catch (e) {
    fail(e);
  }
  render();
}

async function remove() {
  if (!confirm("Remove room correction? Playback is bit-perfect again.")) return;
  problem = message = "";
  try {
    const r = await api(`/room/${encodeURIComponent(deck.id)}/remove`, { method: "POST" });
    kept = null;
    message = r.message || "";
    step = "intro";
    await loadMics();
  } catch (e) {
    fail(e);
  }
  render();
}

async function measureAgain() {
  problem = message = "";
  step = "intro";
  await loadMics();
  render();
}

// ---- drawing --------------------------------------------------------------------------------------------------------
const words = (t, cls = "") => h("p" + cls, t);
const primary = (label, onclick) => h("button.btn.primary", { type: "button", onclick }, label);
const quiet = (label, onclick) => h("button.btn.secondary", { type: "button", onclick }, label);
const waiting = (label) => h("div.room-busy", h("span.spinner"), h("span", label));

function render() {
  if (!body) return;
  const top = [
    problem ? h("p.room-problem", { role: "alert" }, problem) : null,
    message ? h("p.muted.small", message) : null,
  ];
  const of = session?.positions || 5;
  const views = {
    loading: () => [waiting(`Reading ${deckName()}…`)],
    kept: () => keptRows(),
    intro: () => introRows(),
    quiet: () => [waiting("Measuring background noise…")],
    position: () => [
      h("h3.room-heading", "Where to put the microphone"),
      h("div.section-label", `Position ${done + 1} of ${of}`),
      h("p.room-spot", SPOTS[Math.min(done, SPOTS.length - 1)]),
      h("div.dialog-foot", primary("Measure", measure)),
    ],
    measuring: () => [waiting(`Measuring position ${done + 1} of ${of}… Keep quiet.`)],
    working: () => [waiting("Working out the cuts…")],
    result: () => resultRows(),
  };
  clear(body, ...top, ...views[step]());
}

function introRows() {
  if (!deck) return [];
  const list = mics?.mics || [];
  const choose = window.pywebview?.api?.choose_calibration
    ? h(
        "button.btn.secondary.sm",
        {
          type: "button",
          onclick: async () => {
            const p = await window.pywebview.api.choose_calibration(form.calibration || "");
            if (p) {
              form.calibration = p;
              render();
            }
          },
        },
        "Choose…",
      )
    : null;
  return [
    decks.length > 1
      ? h(
          "label.deck-field",
          h("span.deck-label", "Deck"),
          h(
            "label.field",
            h(
              "select",
              {
                "aria-label": "Deck",
                onchange: (e) => {
                  deck = decks.find((d) => d.id === e.target.value);
                  look();
                },
              },
              ...decks.map((d) => h("option", { value: d.id, selected: d.id === deck.id }, d.name)),
            ),
          ),
        )
      : null,
    words("Measures 5 spots around your seat, then cuts bass peaks below 300 Hz. Nothing is boosted."),
    h(
      "label.deck-field",
      h("span.deck-label", "Microphone"),
      list.length
        ? h(
            "label.field",
            h(
              "select",
              {
                "aria-label": "Microphone",
                onchange: (e) => {
                  form.mic = e.target.value;
                  form.calibration = mics.calibrations?.[form.mic] || "";
                  render();
                },
              },
              ...list.map((m) => h("option", { value: m.name, selected: m.name === form.mic }, m.name)),
            ),
          )
        : h("span.muted", mics?.error || "No microphone found"),
    ),
    h(
      "label.deck-field",
      h("span.deck-label", "Calibration file (optional)"),
      h(
        "div.row",
        h(
          "label.field.grow",
          h("input", {
            value: form.calibration,
            spellcheck: false,
            placeholder: "None",
            "aria-label": "Calibration file",
            oninput: (e) => {
              form.calibration = e.target.value.trim();
            },
          }),
        ),
        choose,
        form.calibration
          ? h(
              "button.btn.ghost.sm",
              {
                type: "button",
                onclick: () => {
                  form.calibration = "";
                  render();
                },
              },
              "Clear",
            )
          : null,
      ),
      h("span.muted.small", "From the microphone's maker (e.g. UMIK-1)"),
    ),
    words(
      "About 5 min. Microphone at your seat, the Deck at your usual volume, the room quiet. Music here pauses.",
      ".muted.small",
    ),
    h(
      "div.dialog-foot",
      unavailable ? h("button.btn.primary", { type: "button", disabled: true }, "Start") : primary("Start", begin),
    ),
  ];
}

function keptRows() {
  const k = kept;
  const when = k.measured ? ` Measured ${day(new Date(k.measured * 1000))}.` : "";
  return [
    h("p.room-spot", `Room correction is ${k.on ? "on" : "off"}.${when}`),
    ...(k.result ? shown(k.result) : [h("div.section-label", "The cuts"), cutList(k.filters || [])]),
    h(
      "div.dialog-foot",
      h("button.btn.danger", { type: "button", onclick: remove }, "Remove room correction"),
      h("span.grow"),
      quiet("Measure again", measureAgain),
      primary(k.on ? "Switch it off" : "Switch it on", () => switchTo(k.on ? "off" : "on")),
    ),
  ];
}

function resultRows() {
  const r = result;
  const cuts = r.filters || [];
  return [
    ...shown(r),
    words("While on, playback isn't bit-perfect.", ".muted.small"),
    h(
      "div.dialog-foot",
      quiet("Measure again", measureAgain),
      cuts.length
        ? applied
          ? primary("Switch the correction off", () => switchTo("off"))
          : primary("Keep the cuts", () => switchTo("apply"))
        : null,
    ),
  ];
}

const MONTHS = [
  "January",
  "February",
  "March",
  "April",
  "May",
  "June",
  "July",
  "August",
  "September",
  "October",
  "November",
  "December",
];
function day(d) {
  return `${d.getDate()} ${MONTHS[d.getMonth()]}${d.getFullYear() === new Date().getFullYear() ? "" : ` ${d.getFullYear()}`}`;
}

const cutList = (cuts) =>
  h(
    "ul.room-cuts",
    ...cuts.map((c) =>
      h("li", h("b", `${Math.round(c.freq)} Hz`), h("span.muted", `−${(-c.gain).toFixed(1)} dB · Q ${c.q.toFixed(1)}`)),
    ),
  );

/** The room report's sentences worth showing: its character, then its tips. */
function sentences(report) {
  const out = [];
  if (report?.character?.text) out.push(report.character.text);
  for (const t of report?.tips || []) out.push(typeof t === "string" ? t : t?.text);
  return out.filter(Boolean);
}

function shown(r) {
  const cuts = r.filters || [];
  const flat = r.flatness || [];
  const mean = flat.length
    ? {
        before: flat.reduce((a, f) => a + f.before, 0) / flat.length,
        after: flat.reduce((a, f) => a + f.after, 0) / flat.length,
      }
    : null;
  const flatter = mean ? ` Bass deviation: ${mean.before.toFixed(1)} → ${mean.after.toFixed(1)} dB.` : "";
  const said = sentences(r.report);
  return [
    curves(r),
    h(
      "div.room-legend",
      h("span.room-key.before"),
      h("span.muted", "Now"),
      h("span.room-key.after"),
      h("span", "With the cuts"),
    ),
    cuts.length
      ? // said plainly, not "booming notes"
        words(
          `Your room makes ${cuts.length === 1 ? "one bass note" : `${cuts.length} bass notes`} too loud.${flatter}`,
        )
      : words("Bass already even: nothing to cut."),
    cuts.length ? h("div.section-label", "The cuts") : null,
    cuts.length ? cutList(cuts) : null,
    said.length ? h("div.section-label", "Your room") : null,
    ...said.map((t) => words(t, ".small")),
  ];
}

// the curves, 20 Hz to 2 kHz on a log scale, ±15 dB around the speakers' own level: before thin and soft, after in
// the ink, the 300 Hz limit marked
function curves(r) {
  const W = 520,
    H = 200,
    left = 34,
    bottom = 18,
    lo = 20,
    hi = 2000,
    range = 15;
  const w = W - left,
    ht = H - bottom;
  const x = (f) => left + w * (Math.log(f / lo) / Math.log(hi / lo));
  const y = (db) => ht / 2 - (Math.max(-range, Math.min(range, db)) / range) * (ht / 2);
  const ns = "http://www.w3.org/2000/svg";
  const el = (tag, attrs, text) => {
    const n = document.createElementNS(ns, tag);
    for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
    if (text != null) n.textContent = text;
    return n;
  };
  const svg = el("svg", {
    viewBox: `0 0 ${W} ${H}`,
    class: "room-curves",
    role: "img",
    "aria-label": "Bass before and after the cuts",
  });
  for (const db of [-10, 0, 10]) {
    svg.append(el("line", { x1: left, x2: W, y1: y(db), y2: y(db), class: "grid" }));
    svg.append(
      el("text", { x: left - 4, y: y(db) + 3, "text-anchor": "end" }, db === 0 ? "0 dB" : `${db > 0 ? "+" : ""}${db}`),
    );
  }
  for (const [f, t] of [
    [30, "30"],
    [100, "100"],
    [300, "300 Hz"],
    [1000, "1k"],
  ]) {
    svg.append(el("line", { x1: x(f), x2: x(f), y1: 0, y2: ht, class: f === 300 ? "grid limit" : "grid" }));
    svg.append(el("text", { x: x(f) + 2, y: H - 4 }, t));
  }
  const path = (v) => {
    let d = "";
    (r.freqs || []).forEach((f, i) => {
      if (f < lo || f > hi || i >= v.length) return;
      d += `${d ? "L" : "M"}${x(f).toFixed(1)},${y(v[i]).toFixed(1)}`;
    });
    return d;
  };
  svg.append(el("path", { d: path(r.before || []), class: "before" }));
  svg.append(el("path", { d: path(r.after || []), class: "after" }));
  return svg;
}
