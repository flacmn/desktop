// Set up a deck (libmn/deck): a flacmn deck's SD card, written from here. Choose the card, the kind of deck, its name
// and the Wi-Fi; the app downloads Raspberry Pi OS Lite (once), adds the deck's first start and writes and checks
// the card. The deck then sets itself up the first time it's turned on (flacmn-pi docs/sd-card.md).

import { api, waitJob } from "./api.js";
import { h, clear, icon, toast, errorText, fmtBytes } from "./ui.js";

let dlg = null,
  body = null,
  data = null,
  job = null;
const form = {
  card: "",
  model: "deck",
  hostname: "flacmn",
  wifi_ssid: "",
  wifi_password: "",
  wifi_country: "",
  ssh: false,
};
let step = "form"; // form | confirm | writing | done
let status = { text: "", pct: 0 };
let result = null;
let typed = "",
  ticked = false; // the confirm's second step: the card's volume name typed, or (no name) a tick
const STAGES = {
  download: "Downloading Raspberry Pi OS",
  unpack: "Unpacking Raspberry Pi OS",
  prepare: "Preparing the card",
  authorise: navigator.platform.startsWith("Win") ? "Waiting for Windows' permission" : "Waiting for your password",
  write: "Writing",
  verify: "Checking what was written",
};

export async function openDeck() {
  if (!dlg) {
    body = h("div.deck-body");
    dlg = h(
      "dialog.tag-dialog.deck-dialog",
      { "aria-label": "Set up a Deck" },
      h(
        "div.dialog-head",
        h("h2.grow", "Set up a Deck"),
        h(
          "button.btn.ghost.sm",
          {
            type: "button",
            onclick: () => {
              if (step !== "writing") dlg.close();
            },
          },
          "Close",
        ),
      ),
      body,
    );
    dlg.addEventListener("cancel", (e) => {
      if (step === "writing") e.preventDefault();
    });
    document.body.append(dlg);
  }
  if (step !== "writing") {
    step = "form";
    result = null;
  }
  if (!data) clear(body, h("p.deck-looking", { role: "status" }, h("span.spinner"), "Looking for cards…"));
  if (!dlg.open) dlg.showModal();
  await refresh(true);
}

async function refresh(first = false) {
  try {
    data = await api("/deck/setup");
    if (first && !form.wifi_country) form.wifi_country = data.defaults.wifi_country || "";
    // never picked for you: the person chooses it
    if (!data.cards.some((c) => c.ok && c.id === form.card)) form.card = "";
    if (data.job_id && step !== "writing") follow(data.job_id);
  } catch (e) {
    clear(body, h("div.empty", icon("alert"), h("b", "Couldn't look for cards"), errorText(e)));
    return;
  }
  render();
}

const label = (text, control, hint) =>
  h("label.deck-field", h("span.deck-label", text), control, hint ? h("span.muted.small", hint) : null);
const input = (key, { upper, ...attrs } = {}) =>
  h(
    "label.field",
    h("input", {
      value: form[key],
      spellcheck: false,
      ...attrs,
      oninput: (e) => {
        form[key] = upper ? e.target.value.toUpperCase() : e.target.value;
      },
    }),
  );

function render() {
  if (!body || !data) return;
  if (step === "writing") return renderWriting();
  if (step === "done") return renderDone();
  if (!data.supported) return clear(body, h("p", "Needs macOS or Windows."));
  if (!data.bundle) return clear(body, h("p", "No Deck image in this build."));
  const card = data.cards.find((c) => c.id === form.card);
  if (step === "confirm" && card) return renderConfirm(card);
  const cards = data.cards,
    ready = cards.some((c) => c.ok);
  if (ready && !form.hostname) form.hostname = "flacmn"; // the answers come back once a card is in
  // Until a card is in, step 1 is the only thing to do: the later steps are greyed, disabled and empty, and the card is
  // looked for every 2 s
  const shown = (v) => (ready ? v : "");
  clear(
    body,
    h(
      "section.deck-step" + (ready ? "" : ".deck-first"),
      h("h3.deck-step-head", h("span.deck-num", "1"), ready ? "SD card" : "Insert an SD card"),
      ready || cards.length
        ? h(
            "div.row",
            h(
              "label.field.grow",
              h(
                "select",
                {
                  "aria-label": "SD card",
                  onchange: (e) => {
                    form.card = e.target.value;
                    render();
                  },
                },
                h(
                  "option",
                  { value: "", selected: !form.card },
                  ready ? "Choose the card" : "None of these can be used",
                ),
                ...cards.map((c) =>
                  h(
                    "option",
                    { value: c.id, disabled: !c.ok, selected: c.id === form.card },
                    `${c.title}${c.ok ? (c.has ? ` · ${c.has}` : "") : ` (not this: ${c.why_not})`}`,
                  ),
                ),
              ),
            ),
            h(
              "button.btn.secondary.sm.icon-only",
              { type: "button", title: "Look again", "aria-label": "Look for cards again", onclick: () => refresh() },
              icon("refresh"),
            ),
          )
        : null,
      ready ? null : h("p.deck-what", "microSD, 4–512 GB, in a card slot or USB reader. It will be erased."),
      ready ? null : h("p.deck-looking", { role: "status" }, h("span.spinner"), "Looking for a card…"),
    ),
    h(
      "fieldset.deck-rest",
      { disabled: !ready, "aria-disabled": String(!ready) },
      h(
        "section.deck-step",
        h("h3.deck-step-head", h("span.deck-num", "2"), "Deck"),
        h(
          "label.field",
          h(
            "select",
            {
              "aria-label": "Deck model",
              onchange: (e) => {
                form.model = e.target.value;
              },
            },
            ready ? null : h("option", { value: "", selected: true }, ""),
            ...(ready ? data.models : []).map((m) =>
              h("option", { value: m.id, selected: m.id === form.model }, m.label),
            ),
          ),
        ),
      ),
      h(
        "section.deck-step",
        h("h3.deck-step-head", h("span.deck-num", "3"), "Name"),
        input("hostname", { "aria-label": "The Deck's name", value: shown(form.hostname) }),
        ready ? h("span.muted.small", `Found on the network as ${form.hostname || "flacmn"}.local`) : null,
      ),
      h(
        "section.deck-step",
        h("h3.deck-step-head", h("span.deck-num", "4"), "Wi-Fi"),
        h(
          "div.deck-pair",
          label(
            "Network",
            input("wifi_ssid", {
              placeholder: ready ? "Empty for Ethernet" : "",
              "aria-label": "Wi-Fi network",
              value: shown(form.wifi_ssid),
            }),
          ),
          label(
            "Password",
            input("wifi_password", {
              type: "password",
              "aria-label": "Wi-Fi password",
              value: shown(form.wifi_password),
            }),
          ),
          label(
            "Country",
            input("wifi_country", {
              maxlength: 2,
              upper: true,
              placeholder: ready ? "GB" : "",
              "aria-label": "Country (two letters)",
              style: { width: "56px" },
              value: shown(form.wifi_country),
            }),
          ),
        ),
        data.defaults.ssh_available
          ? h(
              "label.check",
              h("input", {
                type: "checkbox",
                checked: ready && form.ssh,
                onchange: (e) => {
                  form.ssh = e.target.checked;
                },
              }),
              "Sign in from this computer (SSH)",
            )
          : null,
      ),
    ),
    h(
      "div.dialog-foot",
      h(
        "span.muted.small.grow",
        data.image
          ? `Raspberry Pi OS ${data.image.release || ""} is downloaded`
          : "Downloads Raspberry Pi OS (500 MB) when you write",
      ),
      h("button.btn.primary", { type: "button", disabled: !card, onclick: confirm }, "Write card…"),
    ),
  );
  watch(!ready);
}

// while no card is in, look again every 2 seconds, so the steps open by themselves once one is
let watcher = null;
function watch(on) {
  if (on && !watcher)
    watcher = setInterval(() => {
      if (!dlg?.open || step !== "form") return watch(false);
      refresh();
    }, 2000);
  if (!on && watcher) {
    clearInterval(watcher);
    watcher = null;
  }
}

async function confirm() {
  try {
    // the choices are checked by the app before the card is named for erasing
    if (form.wifi_ssid && !/^[A-Za-z]{2}$/.test(form.wifi_country))
      throw new Error("choose the country the Deck is in (two letters, for its Wi-Fi)");
    step = "confirm";
    typed = "";
    ticked = false;
    await refresh(); // what's on the card, read again now, before it's named for erasing
    if (!data.cards.some((c) => c.ok && c.id === form.card)) {
      step = "form";
      render();
      throw new Error("that card can't be used any more: choose it again");
    }
  } catch (e) {
    toast(errorText(e), "bad");
  }
}

// Erase and write: what's on the card, then its volume name typed (or, a card without one, a tick) before the button
// works
const volumeName = (card) => (card.volumes || []).find((v) => v) || "";
function renderConfirm(card) {
  const name = volumeName(card);
  const ready = () => (name ? typed.trim().toLowerCase() === name.toLowerCase() : ticked);
  const go = h("button.btn.danger", { type: "button", disabled: !ready(), onclick: start }, "Erase and write");
  const check = () => {
    go.disabled = !ready();
  };
  clear(
    body,
    h("p", h("b", `Everything on ${card.title} will be erased.`)),
    card.has ? h("p", card.has + ".") : null,
    name
      ? h(
          "label.deck-field",
          h("span.deck-label", `Type ${name} to erase it`),
          h(
            "label.field",
            h("input", {
              value: typed,
              spellcheck: false,
              autocomplete: "off",
              "aria-label": `Type ${name} to erase it`,
              oninput: (e) => {
                typed = e.target.value;
                check();
              },
            }),
          ),
        )
      : h(
          "label.check",
          h("input", {
            type: "checkbox",
            checked: ticked,
            onchange: (e) => {
              ticked = e.target.checked;
              check();
            },
          }),
          `Erase ${card.title}`,
        ),
    h(
      "p.muted",
      data.image
        ? "Then the Deck is written and checked."
        : "Downloads Raspberry Pi OS (500 MB), then writes the Deck and checks it.",
    ),
    h(
      "div.dialog-foot",
      h(
        "button.btn.secondary",
        {
          type: "button",
          onclick: () => {
            step = "form";
            render();
          },
        },
        "Back",
      ),
      go,
    ),
  );
}

async function start() {
  try {
    const r = await api("/deck/flash", { method: "POST", body: { ...form } });
    follow(r.job_id);
  } catch (e) {
    step = "form";
    toast(errorText(e), "bad");
    render();
  }
}

async function follow(jobId) {
  job = jobId;
  step = "writing";
  status = { text: "Starting", pct: 0 };
  render();
  try {
    result = await waitJob(jobId, (e) => {
      const name = STAGES[e.stage] || "Working";
      const pct = e.total ? Math.round((100 * e.done) / e.total) : 0;
      status = { text: e.total ? `${name}… ${fmtBytes(e.done)} of ${fmtBytes(e.total)}` : `${name}…`, pct };
      render();
    });
    step = "done";
  } catch (e) {
    step = "form";
    if (e.message !== "cancelled") toast(`The card wasn't written: ${errorText(e)}`, "bad", 12000);
    refresh();
  }
  job = null;
  render();
}

function renderWriting() {
  clear(
    body,
    h("p", status.text),
    h("div.progress.busy", h("i", { style: { width: `${status.pct}%` } })),
    h("p.muted.small", "Leave the card in until it's checked."),
    h(
      "div.dialog-foot",
      h(
        "button.btn.secondary",
        { type: "button", onclick: () => job && api(`/jobs/${job}/cancel`, { method: "POST" }) },
        "Stop",
      ),
    ),
  );
}

function renderDone() {
  const screen = result?.model !== "streamer";
  clear(
    body,
    h("p", h("b", `${result?.card || "The card"} is ready.`)),
    h("p", "Put it in the Deck and turn it on. First start: about 10 min, online."),
    h(
      "p",
      screen
        ? "Its screen then shows the pairing code."
        : `The phone then finds it as ${result?.hostname || "flacmn"}.`,
    ),
    h("div.dialog-foot", h("button.btn.primary", { type: "button", onclick: () => dlg.close() }, "Done")),
  );
}
