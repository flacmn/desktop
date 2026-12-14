// Send Music › Copy to a folder: the chosen albums' own files copied as they are into a folder chosen with the window's
// picker (a USB stick, another drive), laid out <Artist>/<Album>/... Nothing there is ever written over: a file already
// there at the same size counts as copied, one that differs is left and said. Progress and Cancel while it runs, then
// each album's outcome.

import { api, waitJob } from "./api.js";
import { h, clear, icon, fmtBytes, toast, errorText, stopButton, plural } from "./ui.js";
import { albumPicker, pickedSize } from "./albumpicker.js";

const state = { picked: new Set(), dest: "", plan: null, copying: null, job: null, results: null };
let left = null,
  right = null,
  picker = null;

export function mountCopy(box) {
  left = h("div.card.list-card");
  right = h("div.pane.send-pane");
  box.append(left, right);
}

export function show() {
  picker = albumPicker(
    left,
    state.picked,
    () => {
      state.results = null;
      replan();
    },
    "Albums to copy",
  );
  render();
}

async function choose() {
  const pick = window.pywebview?.api?.choose_folder;
  if (!pick) return;
  const p = await pick(state.dest || "");
  if (p) {
    state.dest = p;
    state.results = null;
    replan();
  }
}

let planning = 0,
  planTimer = 0;
function replan() {
  clearTimeout(planTimer);
  render();
  if (!state.dest || !state.picked.size) {
    state.plan = null;
    return render();
  }
  planTimer = setTimeout(async () => {
    const n = ++planning;
    try {
      const p = await api("/copy/plan", { method: "POST", body: { folders: [...state.picked], dest: state.dest } });
      if (n === planning) state.plan = p;
    } catch (e) {
      if (n === planning) state.plan = { error: errorText(e) };
    }
    render();
  }, 250);
}

function render() {
  if (!right) return;
  const n = state.picked.size,
    p = state.plan,
    bridge = !!window.pywebview?.api?.choose_folder;
  const size = p?.bytes ?? pickedSize(state.picked);
  const tooBig = p?.free != null && p.bytes > p.free;
  const there = (p?.albums || []).filter((a) => a.exists).length;
  const where = bridge
    ? h(
        "div.row.copy-dest",
        h("span.copy-path.grow.ellipsis", { title: state.dest }, icon("folder"), state.dest || "No folder chosen"),
        h(
          "button.btn.secondary",
          { type: "button", disabled: !!state.copying, onclick: choose },
          state.dest ? "Change…" : "Choose a folder…",
        ),
      )
    : h(
        "div.row.copy-dest",
        h(
          "label.field.grow",
          icon("folder"),
          h("input", {
            value: state.dest,
            placeholder: "Folder",
            "aria-label": "Folder to copy into",
            spellcheck: false,
            onchange: (e) => {
              state.dest = e.target.value.trim();
              state.results = null;
              replan();
            },
          }),
        ),
      );
  clear(
    right,
    h(
      "section.send-section",
      { "aria-label": "Where to" },
      h("div.section-head", h("h2", "Copy to a folder")),
      where,
      h("p.muted.small", "Saved as ", h("span.mono", "Artist/Album"), ", unchanged. Existing files are kept."),
    ),
    p?.error ? h("div.finding.warn", icon("alert"), h("span", p.error)) : null,
    tooBig ? h("div.finding.warn", icon("alert"), h("span", `Not enough room there: ${fmtBytes(p.free)} free`)) : null,
    there
      ? h(
          "div.finding",
          icon("info"),
          h(
            "span",
            `${there} of these albums ${there === 1 ? "is" : "are"} there already: only what's missing is copied`,
          ),
        )
      : null,
    h(
      "div.send-go",
      state.copying
        ? h(
            "div.grow",
            h("div.small", state.copying.text),
            h("div.progress", h("i", { style: { width: `${state.copying.pct}%` } })),
          )
        : h(
            "div.grow.muted",
            n
              ? `${plural(n, "album")} · ${fmtBytes(size)}${p?.free != null ? ` · ${fmtBytes(p.free)} free there` : ""}`
              : "Choose albums on the left",
          ),
      state.copying
        ? stopButton(state.job, { cls: "secondary.lg" })
        : h(
            "button.btn.primary.lg",
            { type: "button", disabled: !n || !state.dest || tooBig || !!p?.error, onclick: run },
            icon("copy"),
            "Copy",
          ),
    ),
    renderResults(),
  );
}

function renderResults() {
  const r = state.results;
  if (!r) return null;
  return h(
    "section.send-offer",
    { "aria-label": "Copied" },
    h("div.section-head", h("h2", "Copied"), h("span.muted.small.ellipsis", r.dest)),
    h(
      "ul.offer-list.scroll",
      ...r.albums.map((a) =>
        h(
          "li",
          h(
            "div.grow",
            h("b.ellipsis", a.target),
            h(
              "span.muted.small",
              a.error
                ? ` ${a.error}`
                : ` ${plural(a.copied, "file")}${a.have ? `, ${a.have} there already` : ""} · ${fmtBytes(a.bytes)}`,
            ),
          ),
          h(
            "span.small" + (a.error ? ".copy-bad" : ".sent-done"),
            a.error ? (a.copied ? "Partly" : "Not copied") : "Copied",
          ),
        ),
      ),
    ),
  );
}

async function run() {
  const folders = [...state.picked];
  state.copying = { text: "Starting…", pct: 0 };
  state.results = null;
  render();
  try {
    const { job_id } = await api("/copy/run", { method: "POST", body: { folders, dest: state.dest } });
    state.job = job_id;
    const r = await waitJob(job_id, (e) => {
      if (e.stage !== "copy") return;
      state.copying = {
        text: `Album ${e.index} of ${e.total}: ${e.album}${e.file ? ` · ${e.file}` : ""}`,
        pct: e.bytes ? (100 * e.done) / e.bytes : 0,
      };
      render();
    });
    state.results = r;
    toast(
      r.failed ? `${plural(r.failed, "album")} not copied` : `Copied ${fmtBytes(r.bytes)}`,
      r.failed ? "bad" : "good",
    );
  } catch (e) {
    toast(
      String(e.message) === "cancelled" ? "Copy cancelled" : `Couldn't copy: ${errorText(e)}`,
      String(e.message) === "cancelled" ? "" : "bad",
      7000,
    );
  } finally {
    state.copying = null;
    state.job = null;
    replan();
  }
}
