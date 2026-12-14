// Send Music › Phone: albums from the library to flacmn on the phone, over the Wi-Fi (phone.py, phonelink.py). Mounted
// by sendmusic.js in its frame. Three steps on one screen: first syncing with the phone (it finds this computer on the
// same network and pairs once with the 6-digit code shown here), then choosing albums and the file format (each format
// with the size it would take on the phone), then Send to phone: what needs converting is converted, and the phone
// copies the albums by itself while flacmn is open on it. What's sent stays On my phone (phonesync.py): offered each time the
// phone connects, so a fixed tag reaches it, until Remove takes it off (the phone deletes its copy next time). The
// choice is a size, Small, Medium or Large (decide.py): each album's format follows from what its audio really is.
// Medium is chosen to start with; no size is recommended and nothing the phone reports about its listening changes
// them; a size bigger than the phone's free space is marked. Under Advanced: one format for every album, then each
// album's format in the chosen size.

import { api, on, waitJob, notAnswering, cancelJob } from "./api.js";
import { h, clear, icon, fmtBytes, toast, errorText, albumQualityChip, plural } from "./ui.js";
import { albums, coverThumb } from "./library.js";
import { parseQuery, matchAlbum } from "./tagsearch.js";

// This computer's name as the phone lists it: the phone drops the "flacmn on " it is advertised with (flacmn-mobile
// receive.dart, shownName), so the steps here name the row the phone really shows
const shown = (name) => (name || "").replace(/^(flacmn deck on |flacmn on |albums sent from )/i, "") || "this computer";

const state = {
  stage: "sync", // sync -> choose -> (sending) -> sent
  link: null, // GET /api/phone
  picked: new Set(), // album folders
  format: "medium", // "small", "medium", "large", or one format for all
  sizes: null,
  available: null,
  formats: null,
  tiers: null, // the estimate's sizes: {small|medium|large: {label, detail, size, choices}}
  room: null, // bytes the phone has room for (its reported free space less a margin), null: not known
  free: null,
  keep: null, // the phone's free bytes, and the margin kept free (decide.keep_free)
  advanced: false,
  overrides: {}, // album folder -> a format chosen by hand under Advanced
  filter: "",
  sending: null, // {job} while albums are made ready
  batch: null, // the last Send, listed at the bottom: {folders, made: Set, failed: Set, stopped: Set, converting, stopping}
  failed: [], // [{folder, name, reason}]: albums the last send couldn't make (service._offer_job)
  pairing: false, // Pair another phone was asked for: the pairing step stays though a phone is paired
  estimating: false, // a size is being worked out for the albums chosen
  sizedFor: "", // the albums the sizes shown were worked out for
  cable: [], // iPhones plugged in: [{serial, name, error?}] (GET /api/iphone); one without an error is sent to by cable
  measuring: 0, // albums whose size is the library's guess while their files are read (the server's "measured" event)
};
let view = null,
  left = null,
  right = null;
const els = {};

export function mountSendApp(viewEl) {
  view = viewEl;
  on("phone", (e) => {
    if (e.status) state.link = e.status;
    if (e.event === "code" && state.link) state.link.code = e.code;
    if ((e.event === "paired" || e.event === "seen") && state.stage === "sync") {
      state.stage = "choose";
      state.pairing = false;
      toast(e.event === "paired" ? `Paired with ${e.device}` : `${e.device} is connected`, "good");
      estimate();
    }
    if (e.event === "have" && state.link && state.stage === "sync") state.stage = "choose";
    if (e.event === "progress" && state.link) {
      const a = state.link.offer.find((x) => x.id === e.album.id);
      if (a) Object.assign(a, e.album);
    }
    if (e.event === "error") toast(e.message, "bad", 8000);
    if (e.event === "measured" && state.picked.size) estimateSoon();
    render();
  });
  on("quality", (e) => {
    if (state.picked.has(e.folder)) estimateSoon();
  });
}

let soon = 0;
function estimateSoon() {
  clearTimeout(soon);
  soon = setTimeout(estimate, 400);
}

/** The tab was opened: be found by the phone (a fresh code each time it is waiting). */
// a plugged-in iPhone is looked for while this page is on screen
let cablePoll = 0;
async function lookForCable() {
  if (!view?.isConnected || view.offsetParent === null) return;
  try {
    const r = await api("/iphone");
    const was = JSON.stringify(state.cable);
    state.cable = r.devices || [];
    if (cableOk() && state.stage === "sync") {
      state.stage = "choose";
      estimate();
    }
    if (JSON.stringify(state.cable) !== was) render();
  } catch {
    /* no USB service: Wi-Fi only */
  }
}
const cableOk = () => state.cable.find((d) => !d.error);

/** Albums ticked on Albums: exactly those, at Medium; the pairing step first if no phone is paired. */
export function chooseAlbums(folders) {
  state.picked = new Set(folders);
  state.overrides = {};
  state.format = "medium";
  state.filter = "";
  state.sizes = state.tiers = null;
  state.stage = state.link?.phones?.length ? "choose" : "sync";
  state.pairing = false;
  left = right = null; // the list is drawn again with these chosen
}

export async function show() {
  clearInterval(cablePoll);
  cablePoll = setInterval(lookForCable, 4000);
  lookForCable();
  render(); // straight away: the page says it's starting while the link comes up
  try {
    state.link = await api("/phone/start", { method: "POST" });
  } catch (e) {
    state.link = { running: false, error: errorText(e), offline: notAnswering(e) };
  }
  // a phone paired already: the albums, not a new code
  if (state.stage === "sync" && !state.pairing && state.link?.phones?.length) state.stage = "choose";
  render();
  if (state.stage !== "sync") estimate();
}

function render() {
  if (!view) return;
  if (state.stage === "sync") return renderSync();
  if (!left || !left.isConnected) {
    left = h("div.card.list-card");
    right = h("div.pane.send-pane");
    clear(view, left, right);
    view.classList.remove("send-sync");
    renderList();
  }
  renderSide();
}

// ---- step 1: syncing with the phone ------------------------------------------------------------------------------------
function renderSync() {
  left = right = null;
  view.classList.add("send-sync");
  const l = state.link || {};
  const code = (l.code || "").replace(/^(\d{3})(\d{3})$/, "$1 $2");
  const before = l.phones || [];
  clear(
    view,
    h(
      "div.card.sync-card",
      // a way out: to the albums, chosen before pairing or with a phone paired already
      h(
        "button.btn.ghost.sm.sync-back",
        { type: "button", onclick: toAlbums },
        icon("back"),
        before.length || state.picked.size ? "Back to albums" : "Choose albums first",
      ),
      h("h2", "Pair your phone"),
      h("p.sync-how", "On your phone, open flacmn › Devices › ", shown(l.name), " and type this code."),
      h(
        "div.sync-code",
        h("span", { "aria-hidden": "true" }, code || "– – –"),
        h("span.sr-only", l.code ? `Pairing code: ${l.code.split("").join(" ")}` : "The pairing code isn't ready yet"),
      ), // read digit by digit
      h(
        "p.sync-wait",
        l.error
          ? l.offline
            ? l.error
            : `Not on the network: ${l.error}`
          : !state.link
            ? "Starting…"
            : "Waiting for your phone",
      ),
      l.addresses?.length ? h("p.muted.small", `Not listed? Address: ${l.addresses[0]}:${l.port}`) : null,
      before.length
        ? h(
            "div.sync-before",
            h("span.muted", `Paired before: ${before.map((p) => p.device).join(", ")}. `),
            h("button.link", { type: "button", onclick: toAlbums }, "Choose albums now"),
            h("span.muted", " · "),
            h("button.link", { type: "button", onclick: forget }, "Forget paired phones"),
          )
        : null,
    ),
  );
}

function toAlbums() {
  state.stage = "choose";
  state.pairing = false;
  render();
  estimate();
}

function toPairing() {
  state.stage = "sync";
  state.pairing = true;
  render();
}

async function forget() {
  try {
    state.link = await api("/phone/forget", { method: "POST" });
    toast("Paired phones forgotten");
  } catch (e) {
    toast(errorText(e), "bad");
  }
  render();
}

// ---- step 2: the albums ---------------------------------------------------------------------------------------------------
function visible() {
  const terms = parseQuery(state.filter);
  return albums().filter((a) => !terms.length || matchAlbum(a, terms));
}

function renderList() {
  els.filter = h("input", {
    type: "search",
    placeholder: "Search",
    value: state.filter,
    "aria-label": "Search the albums",
    oninput: (e) => {
      state.filter = e.target.value;
      renderRows();
    },
  });
  els.meta = h("div.row.list-meta");
  els.rows = h("ul.list.scroll", { "aria-label": "Albums to send" });
  clear(left, h("div.list-head", h("span.field", icon("search"), els.filter), els.meta), els.rows);
  renderRows();
}

function renderRows() {
  if (!els.rows) return;
  const list = visible(),
    all = list.length && list.every((a) => state.picked.has(a.folder) || a.quality === "unreadable");
  clear(
    els.meta,
    h(
      "h2.list-count.grow",
      state.picked.size ? `${state.picked.size} of ${albums().length} albums chosen` : `${albums().length} albums`,
    ),
    h(
      "button.btn.ghost.sm",
      {
        type: "button",
        disabled: !list.length,
        onclick: () => {
          for (const a of list)
            all || a.quality === "unreadable" ? state.picked.delete(a.folder) : state.picked.add(a.folder);
          renderRows();
          estimate();
        },
      },
      all ? "Choose none" : "Choose all",
    ),
  );
  clear(
    els.rows,
    ...list.map((a) => {
      const on = state.picked.has(a.folder);
      return h(
        "li",
        h(
          "label.list-row.pick-row" + (on ? ".on" : ""),
          {},
          h("input.round-check", {
            type: "checkbox",
            checked: on,
            "aria-label": `Send ${a.album}`,
            disabled: a.quality === "unreadable",
            onchange: (e) => {
              e.target.checked ? state.picked.add(a.folder) : state.picked.delete(a.folder);
              renderRows();
              estimate();
            },
          }),
          coverThumb(a, "thumb.lg"),
          h(
            "span.list-main",
            h("b.ellipsis", a.album || a.folder),
            h("span.list-sub.ellipsis", [a.artist, a.year].filter(Boolean).join(" · ")),
          ),
          h("span.list-side", albumQualityChip(a.quality)),
        ),
      );
    }),
  );
}

// ---- the format, the sizes, and Send to phone --------------------------------------------------------------------------------
let estimating = 0;
async function estimate() {
  const n = ++estimating;
  state.estimating = state.picked.size > 0;
  renderSide();
  try {
    for (const f of Object.keys(state.overrides)) if (!state.picked.has(f)) delete state.overrides[f];
    const folders = [...state.picked];
    const r = await api("/phone/estimate", {
      method: "POST",
      body: { folders, overrides: state.overrides },
    });
    if (n !== estimating) return;
    for (const f of r.missing || []) {
      state.picked.delete(f);
      delete state.overrides[f];
    } // renamed or moved since picked
    Object.assign(state, {
      sizes: r.sizes,
      available: r.available,
      formats: r.formats,
      tiers: r.tiers,
      room: r.room,
      free: r.free,
      keep: r.keep,
      measuring: r.measuring || 0,
      sizedFor: folders.join("\n"),
    });
    if (!isTier(state.format) && !state.available[state.format]) state.format = "medium";
  } catch (e) {
    if (n === estimating) state.sizes = null;
  }
  if (n !== estimating) return;
  state.estimating = false;
  renderSide();
}

// while the sizes are worked out: a spinner in their place; while some albums are still read, the guess and a spinner
const sizeText = (text) =>
  state.estimating && state.sizedFor !== [...state.picked].join("\n")
    ? h("span.size-busy", h("span.spinner"), "Measuring…")
    : state.estimating || state.measuring
      ? h("span.size-busy", text, h("span.spinner", { title: "Measuring" }))
      : text;

const isTier = (f) => f === "small" || f === "medium" || f === "large";
const tierOf = () => (isTier(state.format) ? state.format : null);
const chosenSize = () => {
  const t = tierOf();
  return t ? state.tiers?.[t]?.size || 0 : state.sizes?.[state.format] || 0;
};

function renderSide() {
  if (!right) return;
  // "Synced" once the phone has asked for its albums; until then it's only paired
  const l = state.link || {},
    who = l.seen?.device || l.phones?.slice(-1)[0]?.device,
    synced = !!l.seen,
    paired = !!(l.phones?.length || l.seen);
  const n = state.picked.size,
    size = chosenSize();
  const offer = l.offer || [];
  // each list keeps where it was scrolled to: the page is drawn again on every bit of progress
  const scrolled = [...right.querySelectorAll(".scroll")].map((el) => el.scrollTop);
  clear(
    right,
    h(
      "div.send-head",
      h(
        "div.send-phone",
        paired || cableOk() ? icon("check") : null,
        h(
          "div",
          cableOk()
            ? h("b", `${cableOk().name} · cable`)
            : h("b", paired ? `${synced ? "Synced" : "Paired"}${who ? ` with ${who}` : ""}` : "No phone paired"),
          cableOk()
            ? h("span.muted", "Sends by cable")
            : state.cable[0]
              ? h("span.muted", `Cable: ${state.cable[0].error}`)
              : h("span.muted", `On the network as ${shown(l.name)}`),
        ),
      ),
      h(
        "button.btn.ghost.sm",
        { type: "button", onclick: toPairing },
        paired ? "Pair another phone" : "Pair your phone",
      ),
    ),
    h(
      "section.send-formats",
      { "aria-label": "Size on your phone" },
      h(
        "div.section-head",
        h("h2", "Size on your phone"),
        h(
          "span.muted",
          { "aria-live": "polite" },
          n ? `for ${plural(n, "album")}${state.measuring ? ` · measuring ${state.measuring}` : ""}` : "",
        ),
      ),
      renderTiers(),
      renderAdvanced(),
    ),
    h(
      "div.send-go",
      sendingNow()
        ? h("div.grow.muted", trayLine(offer))
        : h(
            "div.grow.muted",
            n
              ? [
                  `${plural(n, "album")} · ${FORMAT_LABEL()} · `,
                  sizeText(`${state.format === "original" ? "" : "about "}${fmtBytes(size)}`),
                ]
              : "Choose albums on the left",
          ),
      sendingNow()
        ? h(
            "button.btn.lg.stop-btn",
            { type: "button", disabled: state.batch.stopping, onclick: stopSend },
            state.batch.stopping ? "Stopping…" : "Stop",
          )
        : h(
            "button.btn.primary.lg",
            { type: "button", disabled: !n, onclick: send },
            icon("download"),
            "Send to Phone",
          ),
    ),
    state.failed?.length
      ? h(
          "section.send-failed",
          { role: "alert", "aria-label": "Not sent" },
          h(
            "div.section-head",
            h("h2", `${plural(state.failed.length, "album")} couldn't be sent`),
            h(
              "button.btn.ghost.sm",
              {
                type: "button",
                onclick: () => {
                  state.failed = [];
                  renderSide();
                },
              },
              "Dismiss",
            ),
          ),
          h(
            "ul.offer-list",
            ...state.failed.map((f) => h("li", h("div.grow", h("b.ellipsis", f.name), h("div.small.muted", f.reason)))),
          ),
        )
      : null,
    // one list at the bottom, the only one that scrolls on this side: the last send's albums, else what's on the phone
    state.batch
      ? renderTray(offer)
      : offer.length
        ? h(
            "section.send-offer",
            { "aria-label": "On my phone" },
            h(
              "div.section-head",
              h("h2", "On my phone"),
              h("span.muted", "Comes in by itself while flacmn is open on the phone."),
              // albums still to go: Stop keeps those already on the phone and takes the rest off the list
              offer.some((a) => !(a.on_phone || a.sent >= a.size))
                ? h("button.btn.sm", { type: "button", onclick: () => stopWaiting(offer) }, "Stop")
                : null,
            ),
            // what Remove does, on the screen
            h("p.muted.small", "Removed at the phone's next sync."),
            h(
              "ul.offer-list.scroll",
              ...offer.map((a) => {
                const done = a.on_phone || a.sent >= a.size;
                return h(
                  "li",
                  h(
                    "div.grow",
                    h("b.ellipsis", a.title),
                    h("span.muted.small", ` ${a.artist} · ${fmtBytes(a.size)}`),
                    done
                      ? null
                      : h(
                          "div.progress",
                          h("i", { style: { width: `${a.size ? Math.round((100 * a.sent) / a.size) : 0}%` } }),
                        ),
                  ),
                  h(
                    "span.small" + (done ? ".sent-done" : ".muted"),
                    done ? "On the phone" : a.sent ? `${Math.round((100 * a.sent) / a.size)} %` : "Waiting for phone",
                  ),
                  h("button.btn.ghost.sm", { type: "button", onclick: () => removeFromPhone(a) }, "Remove"),
                );
              }),
            ),
          )
        : null,
  );
  right.querySelectorAll(".scroll").forEach((el, i) => {
    if (scrolled[i]) el.scrollTop = scrolled[i];
  });
}

// ---- the albums of the last Send, at the bottom: converted first (a spinner on each), then to the phone one by one --
function rowState(folder, offer) {
  const b = state.batch;
  if (b.stopped.has(folder)) return { text: "Stopped" };
  if (b.failed.has(folder)) return { text: "Not sent" };
  // each album goes to the phone as soon as it's converted, while the next one converts
  if (b.cable) {
    if (b.copied.has(folder)) return { text: "Sent", done: true };
    const c = b.copying[folder];
    if (c && c.size)
      return { text: `${Math.round((100 * c.sent) / c.size)} %`, pct: (100 * c.sent) / c.size, busy: true };
  }
  if (!b.made.has(folder))
    return b.converting && b.making === folder ? { text: "Converting", busy: true } : { text: "Queued" };
  if (b.cable) return { text: "Converted" };
  const a = offer.find((x) => x.folder === folder);
  if (!a) return { text: "Converted" };
  if (a.on_phone || a.sent >= a.size) return { text: "Sent", done: true };
  if (a.sent) return { text: `${Math.round((100 * a.sent) / a.size)} %`, pct: (100 * a.sent) / a.size, busy: true };
  // the phone takes them in order: the first not yet on it is next, the rest queued
  const next = b.folders.find((f) => {
    const x = offer.find((o) => o.folder === f);
    return x && !(x.on_phone || x.sent >= x.size) && !b.stopped.has(f);
  });
  return next === folder ? { text: "Next", busy: true } : { text: "Queued" };
}

const sendingNow = () => {
  const b = state.batch;
  if (!b) return false;
  if (b.converting || b.running) return true;
  if (b.cable) return false;
  const offer = state.link?.offer || [];
  return b.folders.some((f) => !rowState(f, offer).done && !b.stopped.has(f) && !b.failed.has(f));
};

function trayLine(offer) {
  const b = state.batch,
    n = b.folders.length;
  const sent = b.folders.filter((f) => rowState(f, offer).done).length;
  if (b.converting && !sent) return `Converted ${b.made.size} of ${n}`;
  return b.cable ? `Sent ${sent} of ${n} by cable` : `Sent ${sent} of ${n} · open flacmn on the phone`;
}

function renderTray(offer) {
  const b = state.batch;
  if (!b) return null;
  const names = new Map(albums().map((a) => [a.folder, a]));
  return h(
    "section.send-tray",
    { "aria-label": "Sending" },
    h(
      "ul.offer-list.scroll",
      { "aria-live": "polite" },
      ...b.folders.map((f) => {
        const a = names.get(f),
          st = rowState(f, offer);
        return h(
          "li",
          a ? coverThumb(a, "thumb") : null,
          h(
            "div.grow",
            h("b.ellipsis", a?.album || f),
            h("span.muted.small", a?.artist ? ` ${a.artist}` : ""),
            st.pct != null ? h("div.progress", h("i", { style: { width: `${st.pct}%` } })) : null,
          ),
          h(
            "span.small.tray-state" + (st.done ? ".sent-done" : ".muted"),
            st.busy ? h("span.spinner") : st.done ? icon("check") : null,
            st.text,
          ),
        );
      }),
    ),
  );
}

async function stopWaiting(offer) {
  const folders = offer.filter((a) => !(a.on_phone || a.sent >= a.size)).map((a) => a.folder);
  try {
    const r = await api("/phone/stop-send", { method: "POST", body: { folders } });
    state.link = r.status;
    toast(`Stopped ${r.stopped.length} album${r.stopped.length === 1 ? "" : "s"}`);
  } catch (e) {
    toast(`Couldn't stop: ${errorText(e)}`, "bad", 8000);
  }
  renderSide();
}

async function stopSend() {
  const b = state.batch;
  b.stopping = true;
  renderSide();
  if (b.cable) {
    if (b.job) await cancelJob(b.job).catch(() => {}); // the job ends with what it copied kept (iphone_send)
    return;
  }
  try {
    const r = await api("/phone/stop-send", { method: "POST", body: { folders: b.folders } });
    for (const f of r.stopped || []) b.stopped.add(f);
    state.link = r.status;
    b.converting = false;
    toast(r.kept?.length ? `Stopped · ${plural(r.kept.length, "album")} kept on the phone` : "Stopped");
  } catch (e) {
    toast(`Couldn't stop: ${errorText(e)}`, "bad");
  }
  b.stopping = false;
  renderSide();
}

async function removeFromPhone(a) {
  try {
    state.link = await api("/phone/remove", { method: "POST", body: { folders: [a.folder] } });
    toast(`${a.title} comes off the phone next time it connects`);
  } catch (e) {
    toast(`Couldn't remove it: ${errorText(e)}`, "bad");
  }
  render();
}

const FORMAT_LABEL = () => {
  const t = tierOf();
  if (t) return state.tiers?.[t]?.label || t;
  return (state.formats || []).find((f) => f.id === state.format)?.label || state.format;
};

// ---- the three sizes ------------------------------------------------------------------------------------------------------
function renderTiers() {
  const n = state.picked.size,
    on = tierOf(),
    room = state.room;
  return h(
    "div.tier-list",
    { role: "radiogroup", "aria-label": "Size" },
    ...["small", "medium", "large"].map((t) => {
      const tier = state.tiers?.[t] || { label: t, detail: "" };
      const tooBig = n && room != null && tier.size > room;
      return h(
        "label.tier-card" + (on === t ? ".on" : "") + (tooBig ? ".too-big" : ""),
        h("input", {
          type: "radio",
          name: "send-size",
          value: t,
          checked: on === t,
          onchange: () => {
            state.format = t;
            renderSide();
          },
        }),
        h("span.tier-top", h("b", tier.label)),
        // no bare "—" before albums are chosen: the size shows once there's something to send
        n ? h("span.tier-size", sizeText(`about ${fmtBytes(tier.size || 0)}`)) : null,
        h("span.tier-detail", tier.detail),
        tooBig
          ? h(
              "span.tier-warn",
              `Needs ${fmtBytes(tier.size)} · ${fmtBytes(state.free)} free (${fmtBytes(state.keep)} kept free)`,
            )
          : null,
      );
    }),
  );
}

// ---- Advanced: one format for every album, then a format per album ------------------------------------------------------
function renderAdvanced() {
  const n = state.picked.size;
  const formats = (state.formats || []).map((f) => {
    const ok = state.available?.[f.id] !== false;
    return h(
      "label.format-row" + (state.format === f.id ? ".on" : "") + (ok ? "" : ".off"),
      { title: ok ? "" : "ffmpeg can't make these files" },
      h("input", {
        type: "radio",
        name: "send-format",
        value: f.id,
        checked: state.format === f.id,
        disabled: !ok,
        onchange: () => {
          state.format = f.id;
          renderSide();
        },
      }),
      h("span.format-main", h("b", f.label), h("span", ok ? f.detail : "Not available on this computer")),
      n
        ? h("span.format-size", sizeText(`${f.id === "original" ? "" : "about "}${fmtBytes(state.sizes?.[f.id] || 0)}`))
        : null,
    );
  });
  // the panel is redrawn often (every estimate), so the open state lives in `state`, set on the click itself
  return h(
    "details.send-advanced",
    { open: state.advanced },
    h(
      "summary",
      {
        onclick: (e) => {
          e.preventDefault();
          state.advanced = !state.advanced;
          renderSide();
        },
      },
      "Advanced",
    ),
    h(
      "div.send-one",
      h("h3", "One format for every album"),
      h("div.format-list", { role: "radiogroup", "aria-label": "File format" }, ...formats),
      h("p.muted.small", "MP3 and AAC go unchanged."),
    ),
    tierOf() ? renderPerAlbum() : null,
  );
}

function renderPerAlbum() {
  const t = tierOf(),
    tier = state.tiers?.[t];
  if (!state.picked.size || !tier) return null;
  const names = new Map(albums().map((a) => [a.folder, a]));
  const options = (state.formats || []).filter((f) => state.available?.[f.id] !== false);
  return h(
    "div.suggest",
    h(
      "div.suggest-head",
      h("h3.grow", `${tier.label}, album by album`),
      h("span.suggest-total", `about ${fmtBytes(tier.size || 0)}`),
    ),
    h(
      "ul.suggest-list.scroll",
      ...tier.choices.map((c) => {
        const a = names.get(c.folder);
        const pick = h(
          "select",
          {
            "aria-label": `Format for ${a?.album || c.folder}`,
            onchange: (e) => {
              if (e.target.value) state.overrides[c.folder] = e.target.value;
              else delete state.overrides[c.folder];
              estimate();
            },
          },
          h("option", { value: "", selected: !c.overridden }, tier.label),
          ...options.map((f) => h("option", { value: f.id, selected: c.overridden && c.format === f.id }, f.label)),
        );
        return h(
          "li.suggest-row",
          h("span.list-main", h("b.ellipsis", a?.album || c.folder), h("span.list-sub", c.reason)),
          h("span.suggest-fmt", h("b", c.label), h("span.muted.small", fmtBytes(c.size))),
          h("span.field.sm.suggest-pick", pick),
        );
      }),
    ),
  );
}

async function send() {
  const folders = [...state.picked];
  state.failed = [];
  const cable = cableOk();
  const b = (state.batch = {
    folders,
    cable: !!cable,
    running: true,
    copying: {},
    copied: new Set(),
    made: new Set(),
    failed: new Set(),
    stopped: new Set(),
    converting: true,
    stopping: false,
  });
  renderSide();
  try {
    const { job_id } = await api(cable ? "/iphone/send" : "/phone/send", {
      method: "POST",
      body: { folders, format: state.format, overrides: state.overrides, serial: cable?.serial },
    });
    b.job = job_id;
    const r = await waitJob(job_id, (e) => {
      if (e.stage !== "phone" || state.batch !== b) return;
      if (e.step === "making" && e.folder) b.making = e.folder;
      for (const f of e.done || []) if (b.folders.includes(f)) b.made.add(f);
      if (e.step === "album" && b.folders.includes(e.folder)) b.made.add(e.folder);
      if (e.step === "ready") b.converting = false; // the chosen albums are made: the rest are already on the phone
      if (e.step === "cable") {
        b.copying[e.folder] = { sent: e.sent, size: e.size };
      }
      if (e.step === "cable-done") b.copied.add(e.folder);
      renderSide();
    });
    // an album that couldn't be made doesn't stop the rest (service._offer_job): each is said, with why
    state.failed = r.failed || [];
    for (const f of state.failed) b.failed.add(f.folder);
    for (const f of r.stopped || []) b.stopped.add(f);
    // a convert quicker than the first progress poll still counts as made
    for (const f of b.folders) if (!b.failed.has(f) && !b.stopped.has(f)) b.made.add(f);
    if (b.cable) for (const f of b.folders) if (!b.copied.has(f) && !b.failed.has(f)) b.stopped.add(f);
    state.link = await api("/phone");
  } catch (e) {
    if (b.cable) for (const f of b.folders) if (!b.copied.has(f)) b.stopped.add(f);
    if (errorText(e) !== "cancelled" && !b.stopping && !(b.stopped.size && !b.cable))
      toast(
        b.cable ? `Couldn't send by cable: ${errorText(e)}` : `Couldn't get the albums ready: ${errorText(e)}`,
        "bad",
        8000,
      );
  } finally {
    b.converting = false;
    b.running = false;
    b.stopping = false;
    renderSide();
  }
}
