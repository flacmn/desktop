// Settings: saved as soon as anything changes (PUT /api/settings).

import { api, on } from "./api.js";
import { h, clear, icon, chip, toast, errorText, plural } from "./ui.js";
import { openDeck } from "./deck.js";
import { openRoom, pairedDecks } from "./room.js";
import { setAppearance } from "./wash.js";
import { DOCS, readDoc, render as renderDoc } from "./docs.js";

let view = null;
let current = {};
let health = null;
let decks = []; // paired decks: Tune your room shows once there is one
let reading = null; // the guide open in Settings' place ({id, text}), else null
let folders = null; // GET /api/folders: {main, also: [{id, path, connected, albums, unsorted}]}
let changed = () => {};

export function getSettings() {
  return current;
}

export async function loadSettings() {
  current = await api("/settings");
  setAppearance(current.appearance);
  return current;
}

export function mountSettings(el, opts) {
  view = el;
  changed = opts.changed || changed;
  // the added folders' album counts come once the library is read again; a drive coming or going changes them too
  const again = async () => {
    if (!view.isConnected || view.hidden || reading) return;
    try {
      folders = await api("/folders");
    } catch {
      return; /* kept as it was */
    }
    if (!view.contains(document.activeElement) || !document.activeElement.matches("input")) render(); // not mid-typing
  };
  on("library", again);
  on("folders", again);
  on("drive", again);
}

export async function showSettings() {
  reading = null; // the tab always opens on Settings itself
  try {
    [current, health, decks, folders] = await Promise.all([
      api("/settings"),
      api("/health"),
      pairedDecks(),
      api("/folders"),
    ]);
  } catch (e) {
    toast(errorText(e), "bad");
  }
  render();
}

async function set(values) {
  const was = { ...current };
  try {
    const r = await api("/settings", { method: "PUT", body: values });
    current = r.settings;
    setAppearance(current.appearance);
    if (r.rejected?.length) toast(`Not saved: ${r.rejected.join(", ")}`, "bad");
    changed(current, values, was);
    if ("library" in values) [health, folders] = await Promise.all([api("/health"), api("/folders")]);
  } catch (e) {
    toast(errorText(e), "bad");
  }
  render();
}

// ---- controls -------------------------------------------------------------------------------------------------------
// Settings has no switches left: Send Music, Playlists and
// the deck are always shown (settings.ALWAYS_ON keeps their keys true)
const row = (label, sub, control) => {
  // screen readers hear the row's name on its select
  for (const el of [control, ...(control.querySelectorAll?.("select") || [])])
    if (el.matches?.("select") && !el.hasAttribute("aria-label")) el.setAttribute("aria-label", label);
  return h("div.set-row", h("div.lbl", h("b", label), sub ? h("span", sub) : null), control);
};
function seg(key, options) {
  return h(
    "div.segmented",
    ...options.map(([v, t]) =>
      h(
        "button" + (current[key] === v ? ".on" : ""),
        { type: "button", "aria-pressed": String(current[key] === v), onclick: () => set({ [key]: v }) },
        t,
      ),
    ),
  );
}
function choice(key, options) {
  return h(
    "label.field",
    h(
      "select",
      { onchange: (e) => set({ [key]: e.target.value }) },
      ...options.map(([v, t]) => h("option", { value: v, selected: current[key] === v }, t)),
    ),
  );
}
function folderField(key, placeholder) {
  const full = current[key] || "";
  // a long path is cut in its middle, keeping its end (the folder's own name) in view; whole while it's being edited
  // and on hover
  const fit = () => {
    if (!input.isConnected || document.activeElement === input || !input.clientWidth) return;
    input.value = full;
    let n = full.length;
    while (input.scrollWidth > input.clientWidth && n > 12) {
      n -= 2;
      const head = Math.ceil(n * 0.3);
      input.value = `${full.slice(0, head)}…${full.slice(full.length - (n - head))}`;
    }
  };
  const input = h("input", {
    value: full,
    placeholder,
    spellcheck: false,
    "aria-label": "Library folder",
    title: full,
    onfocus: () => {
      input.value = full;
    },
    onblur: () => fit(),
    onchange: (e) => set({ [key]: e.target.value.trim() }),
  });
  new ResizeObserver(fit).observe(input);
  const browse = window.pywebview?.api?.choose_folder
    ? h(
        "button.btn.secondary",
        {
          onclick: async () => {
            const p = await window.pywebview.api.choose_folder(full);
            if (p) set({ [key]: p });
          },
        },
        "Browse…",
      )
    : null;
  return h("div.row", h("label.field.grow", icon("folder"), input), browse);
}

// ---- the other music folders (libmn/folders.py): their albums are listed with the first folder's; tags, covers and
// ReplayGain may be written there, but no file in them is moved or renamed (filing, Organize files, Merge and Rename
// work in the first folder only)
async function folderCall(path, body) {
  try {
    folders = await api(path, { method: "POST", body });
  } catch (e) {
    toast(errorText(e), "bad");
  }
  render();
}
const addFolder = (path) => path && folderCall("/folders/add", { path });

function folderRow(f) {
  const name =
    f.path
      .replace(/[\\/]+$/, "")
      .split(/[\\/]/)
      .pop() || f.path;
  const facts = !f.connected
    ? "Not connected"
    : [
        f.albums == null ? "Reading…" : `${plural(f.albums, "album")}`,
        f.unsorted ? `${plural(f.unsorted, "folder")} not in Artist/Album` : "",
      ]
        .filter(Boolean)
        .join(" · ");
  return h(
    "div.set-row.set-folder",
    h("div.lbl", { title: f.path }, h("b.ellipsis", name), h("span.ellipsis", f.path), h("span", facts)),
    h(
      "button.btn.secondary.sm",
      { type: "button", "aria-label": `Remove ${name}`, onclick: () => folderCall("/folders/remove", { id: f.id }) },
      "Remove",
    ),
  );
}

function addFolderControl() {
  if (window.pywebview?.api?.choose_folder) {
    return h(
      "button.btn.secondary.sm.set-add-folder",
      {
        type: "button",
        onclick: async () => {
          addFolder(await window.pywebview.api.choose_folder(""));
        },
      },
      icon("plus"),
      "Add folder…",
    );
  }
  // in a browser there's no picker: the path is typed
  const input = h("input", {
    placeholder: "e.g. /Volumes/NAS/Music",
    spellcheck: false,
    "aria-label": "Folder to add",
    onkeydown: (e) => {
      if (e.key === "Enter") addFolder(input.value.trim());
    },
  });
  return h(
    "div.row",
    h("label.field.grow", icon("folder"), input),
    h("button.btn.secondary", { type: "button", onclick: () => addFolder(input.value.trim()) }, "Add"),
  );
}

// ---- Custom tags (customtags.py; owner, 2026-12-09): categories of your own, each with the options it can take, shown
// in Edit tags as a box with a dropdown and written to the songs as a tag of that name. Nothing is measured.
const tagsOf = () => (current.custom_tags || []).map((c) => ({ name: c.name, options: [...c.options] }));
async function setTags(list, made = "") {
  await set({ custom_tags: list });
  const key = (n) =>
    n
      .toUpperCase()
      .replace(/[^A-Z0-9 _-]/g, "")
      .replace(/\s+/g, " ")
      .trim();
  if (made && !(current.custom_tags || []).some((c) => c.key === key(made)))
    toast(`${made}: a tag flacmn already uses`, "bad");
}

function customTagsCard() {
  const cats = tagsOf();
  const add = h("input", {
    placeholder: "e.g. Mood",
    spellcheck: false,
    "aria-label": "New category's name",
    onkeydown: (e) => {
      if (e.key === "Enter") newCategory();
    },
  });
  const newCategory = () => {
    const name = add.value.trim().replace(/\s+/g, " ");
    if (!name) return;
    if (cats.some((c) => c.name.toLowerCase() === name.toLowerCase())) return toast(`There's already a ${name}`, "bad");
    setTags([...cats, { name, options: [] }], name);
  };
  const category = (c, i) => {
    const opt = h("input", {
      placeholder: "Add an option",
      spellcheck: false,
      "aria-label": `New option for ${c.name}`,
      onkeydown: (e) => {
        if (e.key === "Enter") addOption();
      },
    });
    const addOption = () => {
      const v = opt.value.trim().replace(/\s+/g, " ");
      if (!v || c.options.some((o) => o.toLowerCase() === v.toLowerCase())) {
        opt.value = "";
        return;
      }
      cats[i].options.push(v);
      setTags(cats).then(() => view.querySelector(`[aria-label="New option for ${CSS.escape(c.name)}"]`)?.focus());
    };
    return h(
      "div.custom-cat",
      h(
        "div.custom-cat-head",
        h("b", c.name),
        h(
          "button.btn.ghost.sm",
          { type: "button", "aria-label": `Remove ${c.name}`, onclick: () => setTags(cats.filter((_, j) => j !== i)) },
          "Remove",
        ),
      ),
      h(
        "div.custom-opts",
        ...c.options.map((o, j) =>
          h(
            "span.custom-opt",
            o,
            h(
              "button",
              {
                type: "button",
                "aria-label": `Remove ${o} from ${c.name}`,
                onclick: () => {
                  cats[i].options.splice(j, 1);
                  setTags(cats);
                },
              },
              icon("x"),
            ),
          ),
        ),
        h("label.field.sm.custom-add", opt),
        h("button.btn.secondary.sm", { type: "button", onclick: addOption }, "Add"),
      ),
    );
  };
  return h(
    "div.card.set-wide.set-custom",
    h("div.card-head", h("span.card-title", "Custom tags")),
    h(
      "div.set-group",
      ...cats.map(category),
      h(
        "div.row",
        h("label.field.grow", add),
        h("button.btn.secondary", { type: "button", onclick: newCategory }, icon("plus"), "New category"),
      ),
      h(
        "p.set-note",
        cats.length
          ? "Chosen in Edit tags. Written to the songs as tags of these names. Removing one leaves the songs' tags."
          : "Categories of your own, each with its options, chosen in Edit tags.",
      ),
    ),
  );
}

// ---- documentation (docs.js): a guide opens in Settings' place, with one way back -------------------------------------
async function openDoc(id) {
  reading = { id, text: null };
  render();
  try {
    reading.text = await readDoc(id);
  } catch (e) {
    reading.error = errorText(e);
  }
  if (reading?.id === id) render();
}

function closeDoc() {
  reading = null;
  render();
  view.scrollTop = 0;
}

function renderReading() {
  const doc = DOCS.find((d) => d.id === reading.id);
  clear(
    view,
    h(
      "article.doc",
      { "aria-label": doc?.title || "Guide" },
      h("button.tool-link.doc-back", { type: "button", onclick: closeDoc }, "← Settings"),
      reading.error
        ? h("p.set-note", reading.error)
        : reading.text == null
          ? h("p.set-note", h("span.spinner"), " Reading…")
          : h("div.doc-body", ...renderDoc(reading.text)),
    ),
  );
  view.scrollTop = 0;
}

// ---- keeping focus across a redraw ------------------------------------------------------------------------------------
// Every save redraws the page, which replaced the control in use; it is found again by its name and the nth of that
// name, and given focus back with the caret where it was.
const nameOf = (el) => el.getAttribute("aria-label") || el.getAttribute("placeholder") || el.textContent.trim();

function focusedKey() {
  const el = document.activeElement;
  if (!view || !el || el === view || !view.contains(el)) return null;
  const name = nameOf(el);
  const same = [...view.querySelectorAll(el.tagName)].filter((e) => nameOf(e) === name);
  let caret = null;
  try {
    caret = el.selectionStart;
  } catch {
    /* not a text field */
  }
  return { tag: el.tagName, name, n: same.indexOf(el), caret };
}

function refocus(key) {
  const now = document.activeElement;
  if (!key || (now && now !== document.body && !view.contains(now))) return;
  const same = [...view.querySelectorAll(key.tag)].filter((e) => nameOf(e) === key.name);
  const el = same[key.n] || same[0];
  if (!el || el.disabled) return;
  el.focus({ preventScroll: true });
  if (key.caret != null)
    try {
      el.setSelectionRange(key.caret, key.caret);
    } catch {
      /* not a text field */
    }
}

// ---- layout ---------------------------------------------------------------------------------------------------------
function render() {
  if (!view) return;
  if (reading) return renderReading();
  const key = focusedKey();
  draw();
  refocus(key);
}

function draw() {
  const tools = health?.tools || {};
  const libOk = health?.library_ok;
  const toolRow = (name, sub) =>
    h(
      "div.tool-row",
      h("span." + (tools[name] ? "ok" : "no"), icon(tools[name] ? "check" : "alert")),
      h(
        "div.grow",
        { style: { minWidth: 0 } },
        h("b", name),
        h("div.muted.ellipsis", { style: { fontSize: "11.5px" }, title: tools[name] || "" }, tools[name] || sub),
      ),
      chip(tools[name] ? "found" : "not found", tools[name] ? "good" : "warn"),
    );

  // Settings fills the window: the folder, appearance and the deck side by side, Documentation and About across the
  // page under them, and specmn studio's mark at the foot
  clear(
    view,
    h(
      "div.set-cols",
      h("h1.sr-only", "Settings"), // the page's heading for screen readers (the cards' titles are its sections)
      h(
        "div.card",
        h("div.card-head", h("span.card-title", "Music folders")),
        h(
          "div.set-group",
          folderField("library", "e.g. ~/Music or D:\\Music"),
          current.library && !libOk ? chip("Folder not found", "warn", { icon: "alert" }) : null,
          ...(folders?.also || []).map(folderRow),
          current.library ? addFolderControl() : null,
          folders?.also?.length
            ? h(
                "p.set-note",
                "flacmn never moves or renames files in added folders. New music goes to the first folder.",
              )
            : null,
        ),
      ),
      h(
        "div.card",
        h("div.card-head", h("span.card-title", "Appearance")),
        h(
          "div.set-group",
          row(
            "Light or dark",
            "",
            seg("appearance", [
              ["system", "System"],
              ["light", "Light"],
              ["dark", "Dark"],
            ]),
          ),
        ),
      ),
      h(
        "div.card.set-deck",
        // the flacmn logo then "deck": the wordmark, not the word
        h(
          "div.card-head",
          h(
            "h2.card-title.deck-title",
            { "aria-label": "flacmn deck" },
            h("span.set-logo", { "aria-hidden": "true" }),
            h("span.mark-word", { "aria-hidden": "true" }, "deck"),
          ),
        ),
        h(
          "div.set-group",
          row(
            "Set up a Deck",
            "Write its SD card",
            h("button.btn.secondary.sm", { type: "button", onclick: openDeck }, "Set up…"),
          ),
          // once a deck is paired, as on the phone: a microphone here measures the room
          decks.length
            ? row(
                "Tune your room",
                "Evens out bass below 300 Hz at your seat",
                h("button.btn.secondary.sm", { type: "button", onclick: openRoom }, "Tune…"),
              )
            : h("p.set-note", "Tune your room: pair a Deck in Send Music first."),
        ),
      ),
      // Scan audio's quality check: off by default, only the calls it is sure of
      h(
        "div.card.set-wide",
        h("div.card-head", h("span.card-title", "Scan audio")),
        h(
          "div.set-group",
          row(
            "Quality check",
            "Upscaled from 16-bit, or made from an MP3, AAC or Vorbis file. Only calls it's sure of.",
            seg("quality_check", [
              [false, "Off"],
              [true, "On"],
            ]),
          ),
        ),
      ),
      // how Organize files, Merge and filing name folders and songs (naming.py): a few layouts, not a template
      h(
        "div.card.set-wide.set-naming",
        h("div.card-head", h("span.card-title", "Naming")),
        h(
          "div.set-group",
          row(
            "Album folders",
            "",
            choice("folder_layout", [
              ["album-year", "Artist/Album (Year)"],
              ["year-album", "Artist/Year - Album"],
              ["album", "Artist/Album"],
            ]),
          ),
          row(
            "Songs",
            "",
            choice("song_layout", [
              ["nn-title", "01 - Title"],
              ["nn", "01 Title"],
              ["artist", "Artist - 01 - Title"],
            ]),
          ),
          row(
            "Singles and EPs",
            "Organize files and Merge",
            seg("mark_singles", [
              [false, "As albums"],
              [true, "Add [Single], [EP]"],
            ]),
          ),
          h("p.set-note", "For music sorted or filed from now on. Files in place keep their names."),
        ),
      ),
      customTagsCard(),
      // the tools the app needs: shown when one is missing (all found is the usual case, and nothing to do)
      ["flac", "ffmpeg"].every((t) => tools[t])
        ? null
        : h(
            "div.card.set-wide",
            h(
              "div.card-head",
              h("span.card-title.grow", "Tools"),
              h("button.btn.secondary.sm", { onclick: showSettings }, icon("refresh"), "Check again"),
            ),
            toolRow("flac", "encoding and checking FLAC"),
            toolRow("ffmpeg", "spectrum, playback"),
          ),
      // the guides (static/docs), each a row that opens it
      h(
        "div.card.set-wide.set-docs",
        h("div.card-head", h("span.card-title", "Documentation")),
        h(
          "ul.doc-index",
          ...DOCS.map((d) =>
            h(
              "li",
              h(
                "button.doc-open",
                { type: "button", onclick: () => openDoc(d.id) },
                h("span.grow", h("b", d.title), h("span.set-note", d.sub)),
                icon("forward"),
              ),
            ),
          ),
        ),
      ),
      // the trademark and the code's licence; the licences of what ships with it are files beside the app (LICENSE,
      // NOTICE, THIRD-PARTY-NOTICES.md, packaging/libmn.spec), and /api/licences still serves them
      h(
        "div.card.set-wide.set-about",
        h("div.card-head", h("span.card-title", "About")),
        h(
          "div.set-group",
          h(
            "div.about-name",
            h("b", "flacmn™ desktop"),
            health?.version ? h("span.about-version", health.version) : null,
          ),
          h(
            "p.set-note",
            "By specmn studio. Open code under the Apache License 2.0. “flacmn”, “flacmn deck” and the mn mark are trademarks of specmn studio.",
          ),
          h(
            "p.set-note",
            "Third-party licences are in THIRD-PARTY-NOTICES.md beside the app. Source for flac, FFmpeg and LAME is with each release.",
          ),
        ),
      ),
    ),
    // specmn studio's mark at the foot of the page
    h("div.set-foot", h("span.specmn-mark", { role: "img", "aria-label": "specmn studio" })),
  );
}
