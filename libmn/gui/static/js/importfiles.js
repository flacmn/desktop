// Add Music › Files: albums you've downloaded (Bandcamp, Qobuz...), from a folder or a zip (libmn/capture/imports.py).
// Two steps in one place: 1, every album found in the folder or zip, any the library already has left unticked; 2, Next
// copies the ticked ones aside (libmn/inbox.py), each is matched on MusicBrainz, checked for damage, given a cover and
// its loudness, and filed into the library when you say (inbox.js, below the pickers). The originals are never moved or
// changed.

import { api, waitJob } from "./api.js";
import { h, clear, icon, toast, errorText, albumQualityChip, plural } from "./ui.js";
import { getSettings } from "./settings.js";
import { showFiling, render as drawFiling } from "./inbox.js";

const state = { source: "", looking: false, albums: null, picked: new Set(), adding: null, progress: null, waiting: 0 };
let box, header, filing;

export function mountImport(el, opts = {}) {
  box = el;
  header = opts.header || (() => null);
  filing = h("div.files-filing"); // step 2, kept across redraws (inbox.js draws into it)
}

function openFiling() {
  showFiling(filing, {
    changed: () => document.dispatchEvent(new CustomEvent("flacmn:library-changed")),
    counted: (n) => {
      if (n !== state.waiting) {
        state.waiting = n;
        render();
      }
    },
  });
}

export function progress(e) {
  if (e.stage !== "import" || !state.adding) return;
  state.progress = e;
  render();
}

// the folder or zip looked at last is in the field again (settings' import_source), so Look works straight away
export function show() {
  if (!state.source) state.source = getSettings()?.import_source || "";
  render();
  openFiling();
}

async function choose(kind) {
  const bridge = window.pywebview?.api;
  const picked =
    kind === "zip" ? await bridge?.choose_zip?.(state.source || "") : await bridge?.choose_folder?.(state.source || "");
  if (picked) look(picked);
}

async function look(source) {
  state.source = source.trim();
  if (!state.source) return;
  state.looking = true;
  state.albums = null;
  render();
  try {
    const { job_id } = await api("/import/plan", { method: "POST", body: { source: state.source } });
    const r = await waitJob(job_id);
    state.albums = r.albums;
    api("/settings", { method: "PUT", body: { import_source: state.source } }).catch(() => {});
    state.picked = new Set(
      r.albums.map((_, i) => i).filter((i) => !r.albums[i].inbox && (!r.albums[i].have || r.albums[i].better)),
    );
  } catch (e) {
    toast(errorText(e), "bad");
  }
  state.looking = false;
  render();
}

async function add() {
  const chosen = state.albums.filter((_, i) => state.picked.has(i));
  if (!chosen.length) return;
  try {
    const { job_id } = await api("/inbox/import", { method: "POST", body: { albums: chosen } });
    state.adding = job_id;
    state.progress = null;
    render();
    await waitJob(job_id);
    state.albums = null;
  } catch (e) {
    if (String(e.message) !== "cancelled") toast(`Couldn't copy them: ${errorText(e)}`, "bad");
  }
  state.adding = null;
  render();
  openFiling();
}

function render() {
  if (!box) return;
  const bridge = !!window.pywebview?.api;
  const input = h("input", {
    type: "text",
    value: state.source,
    placeholder: "A folder or a .zip",
    id: "import-source",
    onkeydown: (e) => {
      if (e.key === "Enter") look(e.target.value);
    },
  });
  const pickers = bridge
    ? [
        h(
          "button.btn.secondary",
          { type: "button", onclick: () => choose("folder") },
          icon("folder"),
          "Choose a folder…",
        ),
        h("button.btn.secondary", { type: "button", onclick: () => choose("zip") }, "Choose a zip…"),
      ]
    : [
        h("label.small.import-label", { for: "import-source" }, "Folder or zip"), // a visible label
        h("span.field.grow", input),
        h("button.btn.secondary", { type: "button", onclick: () => look(input.value) }, "Find albums"),
      ];
  // nothing chosen yet: the pickers sit in the empty area, not above it
  const bare = isBare();
  clear(
    box,
    h(
      "div.card.import-card",
      (() => {
        const top = header();
        return top ? h("div.list-head", top) : null;
      })(),
      bare ? null : h("div.row.import-pick", ...pickers),
      body(pickers),
    ),
  );
  if (filing.isConnected) drawFiling();
}

const isBare = () => !state.looking && !state.adding && !state.albums && !state.waiting;

function body(pickers) {
  if (state.looking) return h("div.empty", h("span.spinner"), h("b", "Looking for albums"));
  if (state.adding) {
    const p = state.progress;
    const what = p?.step === "copy" ? `Copying ${p.index} of ${p.total}` : "Starting";
    return h("div.empty", h("span.spinner"), h("b", p?.folder || "Adding"), h("span", what));
  }
  if (!state.albums && state.waiting) return filing;
  if (!state.albums)
    return h(
      "div.import-empty",
      h("h2", "Add albums"),
      h(
        "div.import-area",
        h("div.import-area-what", "Choose a folder or zip"), // no drop target: the app can't take a drop
        h("div.import-area-sub", "Matched, checked and filed when you say."),
        h("div.row.import-pick", ...pickers),
      ),
    );
  if (!state.albums.length)
    return h("div.empty", icon("alert"), h("b", "No albums there"), state.waiting ? waitingButton() : null);
  const n = state.picked.size;
  return h(
    "div.import-list",
    h(
      "ul.list.scroll",
      { "aria-label": "Albums found" },
      ...state.albums.map((a, i) =>
        h(
          "li",
          h(
            "label.list-row.import-row",
            h("input", {
              type: "checkbox",
              checked: state.picked.has(i),
              "aria-label": `Add ${a.artist} · ${a.album}`,
              onchange: (e) => {
                e.target.checked ? state.picked.add(i) : state.picked.delete(i);
                render();
              },
            }),
            h(
              "span.list-main",
              h("b.ellipsis", `${a.artist} · ${a.album}${a.year ? ` (${a.year})` : ""}`),
              h(
                "span.list-sub.ellipsis",
                { title: a.have ? `Already in your library as ${a.have}` : a.target },
                a.inbox
                  ? "Waiting to be filed"
                  : a.better
                    ? `Better than your copy`
                    : a.have
                      ? `Already in your library`
                      : `${plural(a.tracks, "song")}`,
              ),
            ),
            h("span.list-side", albumQualityChip(a.quality, a.format === "?" ? "" : a.format, true)),
          ),
        ),
      ),
    ),
    h(
      "div.row.import-go",
      state.waiting ? waitingButton() : null,
      h("span.grow"),
      h(
        "button.btn.primary",
        { type: "button", disabled: !n, onclick: add },
        n ? `Next: file ${plural(n, "album")}` : "Next: file them",
        icon("forward"),
      ),
    ),
  );
}

// albums copied before and not filed yet: step 2 again
function waitingButton() {
  const n = state.waiting;
  return h(
    "button.btn.ghost.sm",
    {
      type: "button",
      onclick: () => {
        state.albums = null;
        render();
      },
    },
    `${plural(n, "album")} waiting to be filed`,
  );
}
