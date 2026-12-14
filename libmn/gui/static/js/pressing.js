// Library → Add pressing info: which pressing the album is. MusicBrainz matches (Edit tags, Health check) fill in the album
// only; this lists the pressings of its release group (date, country, format, label, catalogue number, barcode), those with
// as many tracks as the album first, and the one chosen adds its label, catalogue number and release IDs. Nothing else
// changes.

import { api, waitJob } from "./api.js";
import { h, clear, icon, toast, errorText, plural } from "./ui.js";
import { loadingBox } from "./library.js";

/** Show the pressings in `card`; `done(saved)` when it closes. `match()` opens Match on MusicBrainz, for an album without
 *  a release group yet. */
export async function openPressings(card, folder, done, match) {
  const head = (...extra) =>
    h(
      "div.card-head",
      h("span.card-title", "Add pressing info"),
      h("span.card-sub.grow.ellipsis", folder + "/"),
      ...extra,
      h("button.btn.secondary.sm", { type: "button", onclick: () => done(false) }, "Cancel"),
    );
  clear(card, head(), loadingBox("Searching MusicBrainz…"));
  let r;
  try {
    const { job_id } = await api("/library/pressings", { method: "POST", body: { folder } });
    r = await waitJob(job_id);
  } catch (e) {
    clear(card, head(), h("div.empty", icon("alert"), h("b", "Couldn't look up the pressings"), errorText(e)));
    return;
  }
  if (r.needs_match) {
    clear(
      card,
      head(),
      h(
        "div.empty",
        icon("tag"),
        h("b", "Match the album on MusicBrainz first"),
        h("button.btn.primary.sm", { type: "button", onclick: match }, icon("search"), "Match on MusicBrainz"),
      ),
    );
    return;
  }
  const busy = { id: "" };
  const render = () => {
    const rows = r.pressings.map((x) =>
      h(
        "tr" + (x.same_tracks ? "" : ".other"),
        { title: x.title },
        h("td", x.date || "—"),
        h("td", x.country || "—"),
        h("td", x.formats || "—"),
        h("td.ellipsis", x.label || "—"),
        h("td", x.catalog || "—"),
        h("td", x.barcode || "—"),
        h("td.r", String(x.tracks || "—")),
        h(
          "td.r",
          h(
            "button.btn.sm" + (x.same_tracks ? ".primary" : ".secondary"),
            { type: "button", disabled: !!busy.id, onclick: () => use(x) },
            busy.id === x.release_id ? h("span.spinner") : null,
            "Use",
          ),
        ),
      ),
    );
    clear(
      card,
      head(),
      h(
        "div.folder-line",
        icon("info"),
        h(
          "span",
          `${plural(r.pressings.length, "pressing")} · ${r.tracks}-song ones first. Use sets label and catalogue no.`,
        ),
      ),
      r.pressings.length
        ? h(
            "div.scroll.grow",
            h(
              "table.grid.static.pressing-table",
              h(
                "thead",
                h(
                  "tr",
                  h("th", "Released"),
                  h("th", "Country"),
                  h("th", "Format"),
                  h("th", "Label"),
                  h("th", "Catalogue no."),
                  h("th", "Barcode"),
                  h("th.r", "Tracks"),
                  h("th"),
                ),
              ),
              h("tbody", ...rows),
            ),
          )
        : h("div.empty", icon("search"), h("b", "No pressings on MusicBrainz")),
    );
  };
  async function use(x) {
    busy.id = x.release_id;
    render();
    try {
      const s = await api("/library/pressing", { method: "POST", body: { folder, release_id: x.release_id } });
      toast(
        `Pressing added: ${[x.label, x.catalog, x.country, x.date].filter(Boolean).join(" · ")} (${plural(s.written.length, "file")})`,
        "good",
      );
      for (const f of s.failures || []) toast(f, "bad", 8000);
      done(true);
    } catch (e) {
      busy.id = "";
      render();
      toast(`Couldn't save the pressing: ${errorText(e)}`, "bad", 8000);
    }
  }
  render();
}
