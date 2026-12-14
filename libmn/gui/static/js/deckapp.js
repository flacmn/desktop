// Send Music › flacmn deck: albums from this library onto a flacmn deck's own SD card, over the home network. Find the
// deck (Bonjour, or its address typed), pair once with the 6-digit code on its screen, then choose albums: their own
// files go one at a time, those the deck has already are skipped, each album is finished on the deck before the next,
// and one that fails is said and the next goes on. Only offered when the deck says it takes albums (`receive` in its
// info).

import { api, on, waitJob } from "./api.js";
import { h, clear, icon, fmtBytes, toast, errorText, stopButton, plural } from "./ui.js";
import { albumPicker, pickedSize } from "./albumpicker.js";

const state = {
  status: null, // GET /api/deck: {paired, found, error, device}
  deck: "", // the paired deck in use (its id)
  info: null, // GET /api/deck/{id}: {online, receive, free, error}
  pairing: null, // {host, port, name} being paired, or {typed: true}
  code: "",
  address: "",
  busy: false,
  pairError: "",
  picked: new Set(),
  sending: null, // {text, pct, album}
  job: null,
  results: null,
};
let left = null,
  right = null,
  shown = false;

export function mountDeck(box) {
  left = h("div.card.list-card");
  right = h("div.pane.send-pane");
  box.append(left, right);
  on("deck", (e) => {
    if (e.event === "found" && shown && !state.deck) refresh();
  });
}

export async function show() {
  shown = true;
  albumPicker(left, state.picked, render, "Albums to send to the Deck");
  await refresh();
  if (!state.deck && state.status?.paired?.length === 1) await use(state.status.paired[0].id);
}

export function hide() {
  shown = false;
}

async function refresh() {
  try {
    state.status = await api("/deck");
  } catch (e) {
    state.status = { paired: [], found: [], error: errorText(e) };
  }
  render();
}

async function use(id, keep = false) {
  state.deck = id;
  state.info = null;
  if (!keep) state.results = null;
  render();
  try {
    state.info = await api(`/deck/${encodeURIComponent(id)}`);
  } catch (e) {
    state.info = { online: false, error: errorText(e) };
  }
  render();
}

async function pair() {
  const p = state.pairing;
  state.busy = true;
  state.pairError = "";
  render();
  try {
    const body = p.typed ? { host: state.address, code: state.code } : { host: p.host, port: p.port, code: state.code };
    const r = await api("/deck/pair", { method: "POST", body });
    toast(`Paired with ${r.deck.name}`, "good");
    state.pairing = null;
    state.code = "";
    await refresh();
    state.deck = r.deck.id;
    state.info = r;
  } catch (e) {
    state.pairError = errorText(e);
  } finally {
    state.busy = false;
    render();
  }
}

async function forget(id) {
  try {
    state.status = await api(`/deck/${encodeURIComponent(id)}/forget`, { method: "POST" });
  } catch (e) {
    toast(errorText(e), "bad");
  }
  if (state.deck === id) {
    state.deck = "";
    state.info = null;
  }
  render();
}

function render() {
  if (!right || !shown) return;
  clear(right, ...(state.deck ? renderDeck() : renderFind()));
}

// ---- before a deck is chosen: the decks paired and found, pairing with the code ---------------------------------------
function renderFind() {
  const s = state.status || {},
    paired = s.paired || [],
    ids = new Set(paired.map((d) => d.id));
  const found = (s.found || []).filter((d) => !ids.has(d.id));
  const head = h("div.section-head", h("h2", "Send to the Deck"));
  if (state.pairing) return [head, renderPair()];
  return [
    head,
    paired.length
      ? h(
          "section.send-section",
          { "aria-label": "Paired Decks" },
          h("h3.set-sub", "Paired"),
          h(
            "ul.deck-list",
            ...paired.map((d) =>
              h(
                "li.deck-row",
                icon("deck"),
                h("div.grow", h("b.ellipsis", d.name), h("span.muted.small", `${d.host}:${d.port}`)),
                h("button.btn.ghost.sm", { type: "button", onclick: () => forget(d.id) }, "Forget"),
                h("button.btn.primary.sm", { type: "button", onclick: () => use(d.id) }, "Use"),
              ),
            ),
          ),
        )
      : null,
    h(
      "section.send-section",
      { "aria-label": "Found on the network" },
      h("h3.set-sub", "On this network"),
      found.length
        ? h(
            "ul.deck-list",
            ...found.map((d) =>
              h(
                "li.deck-row",
                icon("deck"),
                h("div.grow", h("b.ellipsis", d.name), h("span.muted.small", `${d.host}:${d.port}`)),
                h(
                  "button.btn.secondary.sm",
                  {
                    type: "button",
                    onclick: () => {
                      state.pairing = d;
                      state.code = "";
                      state.pairError = "";
                      render();
                    },
                  },
                  "Pair",
                ),
              ),
            ),
          )
        : h("div.deck-looking", h("span.spinner"), h("span.muted", s.error || "Looking for a Deck on this network…")),
      h(
        "p.small.muted",
        "Not listed? ",
        h(
          "button.link",
          {
            type: "button",
            onclick: () => {
              state.pairing = { typed: true };
              state.code = "";
              state.pairError = "";
              render();
            },
          },
          "Type its address",
        ),
        " (the Deck's Home screen, under Pairing code).",
      ),
    ),
  ];
}

function renderPair() {
  const p = state.pairing;
  const code = h("input.deck-code", {
    value: state.code,
    inputmode: "numeric",
    maxlength: 7,
    placeholder: "000 000",
    autocomplete: "off",
    "aria-label": "Pairing code",
    oninput: (e) => {
      state.code = e.target.value;
    },
    onkeydown: (e) => {
      if (e.key === "Enter") pair();
    },
  });
  const rows = [
    p.typed
      ? h(
          "label.deck-field",
          h("span.set-sub", "Address"),
          h(
            "span.field",
            h("input", {
              value: state.address,
              placeholder: "192.168.1.20 or flacmn-deck.local",
              spellcheck: false,
              "aria-label": "The Deck's address",
              oninput: (e) => {
                state.address = e.target.value;
              },
            }),
          ),
        )
      : h("div.deck-row", icon("deck"), h("div.grow", h("b", p.name), h("span.muted.small", `${p.host}:${p.port}`))),
    h("label.deck-field", h("span.set-sub", "Pairing code"), h("span.field", code)),
    h(
      "p.small.muted",
      `The code on the Deck's screen. It lists this computer as ${state.status?.device || "this computer"}.`,
    ),
    state.pairError ? h("div.finding.warn", icon("alert"), h("span", state.pairError)) : null,
    h(
      "div.row",
      h(
        "button.btn.ghost",
        {
          type: "button",
          onclick: () => {
            state.pairing = null;
            render();
          },
        },
        "Back",
      ),
      h("span.grow"),
      h(
        "button.btn.primary",
        { type: "button", disabled: state.busy, onclick: pair },
        state.busy ? h("span.spinner") : null,
        "Pair",
      ),
    ),
  ];
  setTimeout(() => code.focus(), 0);
  return h("section.send-section.deck-pair", { "aria-label": "Pair with the Deck" }, ...rows);
}

// ---- a deck chosen: its space, the albums, Send and each album's outcome ---------------------------------------------
function renderDeck() {
  const d = (state.status?.paired || []).find((x) => x.id === state.deck) || { name: state.info?.name || "Deck" };
  const info = state.info,
    n = state.picked.size,
    size = pickedSize(state.picked);
  const ready = info?.online && info.receive;
  const tooBig = ready && info.free != null && size > info.free;
  return [
    h(
      "div.send-head",
      h(
        "div.send-phone",
        icon(ready ? "check" : info ? "alert" : "deck"),
        h(
          "div",
          h("b", info?.name || d.name),
          h(
            "span.muted",
            !info ? "Asking the Deck…" : ready ? `${fmtBytes(info.free)} free on its SD card` : info.error,
          ),
        ),
      ),
      h(
        "div.row",
        info && !ready
          ? h("button.btn.ghost.sm", { type: "button", onclick: () => use(state.deck) }, icon("refresh"), "Try again")
          : null,
        h(
          "button.btn.ghost.sm",
          {
            type: "button",
            disabled: !!state.sending,
            onclick: () => {
              state.deck = "";
              state.info = null;
              refresh();
            },
          },
          "Another Deck",
        ),
      ),
    ),
    info?.unpaired
      ? h(
          "div.finding.warn",
          icon("alert"),
          h("span", "Pair again: "),
          h(
            "button.link",
            {
              type: "button",
              onclick: async () => {
                await forget(state.deck);
              },
            },
            "Forget this Deck",
          ),
        )
      : null,
    tooBig ? h("div.finding.warn", icon("alert"), h("span", `Too big: ${fmtBytes(info.free)} free on the Deck`)) : null,
    h("p.muted.small", "Files go unchanged. Albums already on the Deck are skipped."),
    h(
      "div.send-go",
      state.sending
        ? h(
            "div.grow",
            h("div.small", state.sending.text),
            h("div.progress", h("i", { style: { width: `${state.sending.pct}%` } })),
          )
        : h("div.grow.muted", n ? `${plural(n, "album")} · about ${fmtBytes(size)}` : "Choose albums on the left"),
      state.sending
        ? stopButton(state.job, { cls: "secondary.lg" })
        : h(
            "button.btn.primary.lg",
            { type: "button", disabled: !n || !ready || tooBig, onclick: send },
            icon("deck"),
            "Send to Deck",
          ),
    ),
    renderResults(),
  ];
}

function renderResults() {
  const r = state.results;
  if (!r?.length) return null;
  return h(
    "section.send-offer",
    { "aria-label": "Sent" },
    h("div.section-head", h("h2", "Sent")),
    h(
      "ul.offer-list.scroll",
      ...r.map((a) =>
        h(
          "li",
          h(
            "div.grow",
            h("b.ellipsis", a.album),
            h(
              "span.muted.small",
              a.error
                ? ` ${a.error}`
                : ` ${plural(a.sent, "file")} sent${a.have ? `, ${a.have} already there` : ""} · ${fmtBytes(a.bytes)}` +
                    (a.not_played?.length ? " · WavPack, APE, DSD: stored, not played" : ""),
            ),
          ),
          h("span.small" + (a.error ? ".copy-bad" : ".sent-done"), a.error ? "Not sent" : "On the Deck"),
        ),
      ),
    ),
  );
}

async function send() {
  const folders = [...state.picked];
  state.sending = { text: "Starting…", pct: 0 };
  state.results = [];
  render();
  const off = on("deck", (e) => {
    if (e.event === "album") {
      state.results.push(e.result);
      render();
    }
  });
  try {
    const { job_id } = await api(`/deck/${encodeURIComponent(state.deck)}/send`, { method: "POST", body: { folders } });
    state.job = job_id;
    const r = await waitJob(job_id, (e) => {
      if (e.stage !== "deck") return;
      const within = e.step === "file" && e.bytes ? e.done / e.bytes : 0;
      state.sending = {
        text: `Album ${e.index} of ${e.total}: ${e.album}${e.file ? ` · ${e.file}` : ""}`,
        pct: (100 * (e.index - 1 + within)) / e.total,
      };
      render();
    });
    state.results = r.albums;
    toast(r.failed ? `${plural(r.failed, "album")} couldn't be sent` : "On the Deck", r.failed ? "bad" : "good", 7000);
  } catch (e) {
    toast(
      String(e.message) === "cancelled" ? "Stopped. Send again to finish." : `Couldn't send: ${errorText(e)}`,
      String(e.message) === "cancelled" ? "" : "bad",
      8000,
    );
  } finally {
    off();
    state.sending = null;
    state.job = null;
    if (!state.results?.length) state.results = null;
    if (state.deck) use(state.deck, true); // its free space now
  }
}
