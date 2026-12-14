// Undo a tag save (retag.undo): every save of an album's tags keeps what its files said before, so it can be put back.
// After a save the toast offers Undo, and the album's page shows Undo tag changes whenever the server still keeps a
// save of that album (`ask` on opening it). `lastSave` is read by library.js.

import { api } from "./api.js";
import { toast, errorText, plural } from "./ui.js";

export const lastSave = { folder: "", id: "" };
const listeners = new Set();

/** Called with no arguments whenever the last save changes (saved, undone or forgotten). */
export function onSaveChange(fn) {
  listeners.add(fn);
}
const changed = () => {
  for (const fn of listeners) fn();
};

/** Remember a save that can be undone and say so in a toast with Undo. `after` runs once it's undone. */
export function saved(folder, result, text, after) {
  if (!result?.undo) {
    toast(text, "good");
    return;
  }
  Object.assign(lastSave, { folder, id: result.undo });
  changed();
  toast(text, "good", 10000, { label: "Undo", fn: () => undo(folder, result.undo, after) });
}

/** Forget the album's Undo button (another album was opened). The save stays undoable from Edit tags' history. */
export function forget() {
  if (!lastSave.folder) return;
  Object.assign(lastSave, { folder: "", id: "" });
  changed();
}

/** Ask the server for the album's newest save that can be undone (kept in the data folder, the last 20 albums), so
 * its page offers Undo tag changes however long ago the save was. */
export async function ask(folder) {
  try {
    const r = await api("/library/tags/undo", { query: { folder } });
    if (r?.undo?.id && (lastSave.folder !== folder || lastSave.id !== r.undo.id)) {
      Object.assign(lastSave, { folder, id: r.undo.id });
      changed();
    }
  } catch {
    /* no undo to offer */
  }
}

let undoing = false; // one undo at a time: a second click while it runs does nothing

export async function undo(folder, id, after) {
  if (undoing) return null;
  undoing = true;
  try {
    const r = await api("/library/tags/undo", { method: "POST", body: { folder, undo: id || "" } });
    if (lastSave.folder === folder) Object.assign(lastSave, { folder: "", id: "" });
    changed();
    const n = r.restored.length,
      m = r.renamed.length;
    toast(
      n || m ? `Undone: tags restored${m ? `, ${plural(m, "file")} renamed back` : ""}` : "Nothing to put back",
      "good",
    );
    for (const f of r.failures || []) toast(f, "bad", 8000);
    if (after) after();
    return r;
  } catch (e) {
    toast(`Couldn't undo: ${errorText(e)}`, "bad", 8000);
    return null;
  } finally {
    undoing = false;
  }
}

// the ticks as the server takes them: a side change is left in each file it touches ("files:ALBUM|<file>")
export function keptFor(kept, diff) {
  const rows = new Map(diff.filter((x) => x.field.startsWith("files:")).map((x) => [x.field, x.sources || []]));
  return [...kept].flatMap((k) => (rows.has(k) ? rows.get(k).map((s) => `${k}|${s}`) : [k]));
}
