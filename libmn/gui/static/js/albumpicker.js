// Send Music's list of albums to choose (flacmn deck, Copy to a folder): the library's albums with a tick each, a tag
// search and Choose all, as Send to phone's list is.

import { h, clear, icon, albumQualityChip } from "./ui.js";
import { albums, coverThumb } from "./library.js";
import { parseQuery, matchAlbum } from "./tagsearch.js";

/** A list card into `card`. `picked` is a Set of album folders; `changed()` is called after each change. */
export function albumPicker(card, picked, changed, label = "Albums to send") {
  let filter = "";
  const input = h("input", {
    type: "search",
    placeholder: "Search",
    "aria-label": "Search the albums",
    oninput: (e) => {
      filter = e.target.value;
      rows();
    },
  });
  const meta = h("div.row.list-meta");
  const list = h("ul.list.scroll", { "aria-label": label });
  clear(card, h("div.list-head", h("span.field", icon("search"), input), meta), list);

  function rows() {
    const terms = parseQuery(filter);
    const shown = albums().filter((a) => !terms.length || matchAlbum(a, terms));
    const all = shown.length && shown.every((a) => picked.has(a.folder) || a.quality === "unreadable");
    clear(
      meta,
      h(
        "h2.list-count.grow",
        picked.size ? `${picked.size} of ${albums().length} albums chosen` : `${albums().length} albums`,
      ),
      h(
        "button.btn.ghost.sm",
        {
          type: "button",
          disabled: !shown.length,
          onclick: () => {
            for (const a of shown) all || a.quality === "unreadable" ? picked.delete(a.folder) : picked.add(a.folder);
            rows();
            changed();
          },
        },
        all ? "Choose none" : "Choose all",
      ),
    );
    clear(
      list,
      ...shown.map((a) => {
        const on = picked.has(a.folder);
        return h(
          "li",
          h(
            "label.list-row.pick-row" + (on ? ".on" : ""),
            {},
            h("input.round-check", {
              type: "checkbox",
              checked: on,
              "aria-label": `Choose ${a.album}`,
              disabled: a.quality === "unreadable",
              onchange: (e) => {
                e.target.checked ? picked.add(a.folder) : picked.delete(a.folder);
                rows();
                changed();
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
    if (!shown.length)
      list.append(
        h(
          "li.empty",
          h("b", "No albums"),
          h("span", albums().length ? "Nothing matches the search" : "Read your library in Albums first"),
        ),
      );
  }
  rows();
  return { refresh: rows };
}

/** The chosen albums' size as the library knows it (their audio). */
export function pickedSize(picked) {
  return albums()
    .filter((a) => picked.has(a.folder))
    .reduce((n, a) => n + (a.size || 0), 0);
}
