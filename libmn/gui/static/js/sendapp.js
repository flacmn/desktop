// Send Music › Phone: albums from the library to flacmn on the phone, over the Wi-Fi (phone.py, phonelink.py). Mounted
// by sendmusic.js in its frame. Three steps on one screen: first syncing with the phone (it finds this computer on the
// same network and pairs once with the 6-digit code shown here), then choosing albums and the file format (each format
// with the size it would take on the phone), then Send to phone: what needs converting is converted, and the phone
// copies the albums when you tap Receive on it. What's sent stays On my phone (phonesync.py): offered each time the
// phone connects, so a fixed tag reaches it, until Remove takes it off (the phone deletes its copy next time). The
// choice is a size, Small, Medium or Large (decide.py): each album's format follows from what its audio really is.
// Medium is chosen to start with; no size is recommended and nothing the phone reports about its listening changes
// them; a size bigger than the phone's free space is marked. Under Advanced: one format for every album, then each
// album's format in the chosen size.

import { api, on, waitJob, notAnswering } from "./api.js";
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
  sending: null, // {done, total, text} while albums are made ready
  failed: [], // [{folder, name, reason}]: albums the last send couldn't make (service._offer_job)
  pairing: false, // Pair another phone was asked for: the pairing step stays though a phone is paired
  estimating: false, // a size is being worked out for the albums chosen
  sizedFor: "", // the albums the sizes shown were worked out for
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
export async function show() {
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
        before.length ? "Back to albums" : "Choose albums first",
      ),
      h("h2", "Pair your phone"),
      h("p.sync-how", "On your phone: flacmn › Settings › Receive from computer › ", shown(l.name), ", then type"),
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
  clear(
    right,
    h(
      "div.send-head",
      h(
        "div.send-phone",
        paired ? icon("check") : null,
        h(
          "div",
          h("b", paired ? `${synced ? "Synced" : "Paired"}${who ? ` with ${who}` : ""}` : "No phone paired"),
          h("span.muted", `On the network as ${shown(l.name)}`),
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
      state.sending
        ? h(
            "div.grow",
            h("div.small", state.sending.text),
            h("div.progress", h("i", { style: { width: `${state.sending.pct}%` } })),
          )
        : h(
            "div.grow.muted",
            n
              ? [
                  `${plural(n, "album")} · ${FORMAT_LABEL()} · `,
                  sizeText(`${state.format === "original" ? "" : "about "}${fmtBytes(size)}`),
                ]
              : "Choose albums on the left",
          ),
      h(
        "button.btn.primary.lg",
        { type: "button", disabled: !n || !!state.sending, onclick: send },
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
    offer.length
      ? h(
          "section.send-offer",
          { "aria-label": "On my phone" },
          h(
            "div.section-head",
            h("h2", "On my phone"),
            h("span.muted", `On the phone: Receive from computer › ${shown(l.name)} › Receive`),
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
                  done ? "On the phone" : a.sent ? `${Math.round((100 * a.sent) / a.size)} %` : "Waiting",
                ),
                h("button.btn.ghost.sm", { type: "button", onclick: () => removeFromPhone(a) }, "Remove"),
              );
            }),
          ),
        )
      : null,
  );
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
  state.sending = { text: "Getting the albums ready…", pct: 0 };
  renderSide();
  try {
    const { job_id } = await api("/phone/send", {
      method: "POST",
      body: { folders, format: state.format, overrides: state.overrides },
    });
    const r = await waitJob(job_id, (e) => {
      if (e.stage !== "phone") return;
      if (e.step === "album")
        state.sending = { text: `Album ${e.index} of ${e.total}`, pct: (100 * (e.index - 1)) / e.total };
      if (e.step === "convert")
        state.sending = { ...state.sending, text: `${e.album}: converting ${e.index} of ${e.total}` };
      renderSide();
    });
    if (r.albums)
      toast(
        `${plural(r.albums, "album")} (${fmtBytes(r.bytes)}) ready. Your phone takes them by itself while flacmn is open on it.`,
        "good",
        8000,
      );
    // an album that couldn't be made doesn't stop the rest (service._offer_job): each is said, with why
    state.failed = r.failed || [];
    state.link = await api("/phone");
  } catch (e) {
    toast(`Couldn't get the albums ready: ${errorText(e)}`, "bad", 8000);
  } finally {
    state.sending = null;
    renderSide();
  }
}
