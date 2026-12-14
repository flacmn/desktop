// Add Music › Files, step 2: file the albums found (libmn/inbox.py keeps them, copied, in the music folder's hidden
// .flacmn-inbox until filed). Each is looked over in the background (its MusicBrainz release, the CD its track lengths
// say, a cover, damage, loudness, tidy tags), then shown as one card: where it will go, what its tags would change,
// what was found. File writes it all and moves it into the library; File as it is only moves it; Don't add puts the
// copy in the Trash (the originals are never touched). There is no Inbox tab or watched folder any more. An album the
// library already has is never filed as a second copy: it says "Already in your library" and where, with Don't add, and
// Replace the library's copy when this one is the better.

import { api, url, waitJob, on } from "./api.js";
import { h, clear, icon, toast, errorText, withUnits, plural } from "./ui.js";

const st = {
  el: null,
  changed: null,
  counted: null,
  items: null,
  preparing: null,
  progress: null,
  error: "",
  open: new Set(), // cards showing every change
  busy: new Set(), // ids being filed, removed or rematched
  asking: "", // the album whose Replace is being asked about
};
let listening = false;

/** The albums to file, in `el` (Add Music › Files keeps it); changed() after albums were filed; counted(n) after each
 *  read, with how many wait. */
export function showFiling(el, { changed, counted } = {}) {
  Object.assign(st, { el, changed, counted });
  if (!listening) {
    listening = true;
    on("inbox", () => {
      if (shown()) load();
    });
    on("progress", (e) => {
      // the look-over's progress: which album, which step
      if (e.job_id && e.job_id === st.preparing && shown()) {
        st.progress = e;
        render();
      }
    });
  }
  load();
  render();
}

async function load() {
  try {
    const d = await api("/inbox");
    st.items = d.items || [];
    st.preparing = d.preparing || null;
    st.error = "";
    if (!st.preparing) st.progress = null;
    else if (d.progress && !st.progress) st.progress = d.progress; // opened after the look-over started
  } catch (e) {
    st.error = errorText(e);
  }
  st.counted?.(st.items?.length || 0);
  render();
}

// drawn only while Files shows it
const shown = () => !!st.el?.isConnected;

async function act(item, path, body, done) {
  st.busy.add(item.id);
  render();
  try {
    const r = await api(`/inbox/${item.id}/${path}`, { method: "POST", body: body || {} });
    done?.(r);
  } catch (e) {
    toast(errorText(e), "bad");
  }
  st.busy.delete(item.id);
  load();
}

// a cover from an image on this computer, as Upload cover on an album's page: File puts it in place of the album's own
function chooseCover(item) {
  const input = h("input", { type: "file", accept: "image/jpeg,image/png" });
  input.onchange = async () => {
    const f = input.files?.[0];
    if (!f) return;
    st.busy.add(item.id);
    render();
    try {
      const r = await fetch(url(`/inbox/${item.id}/cover`), {
        method: "POST",
        headers: { "content-type": f.type || "application/octet-stream" },
        body: f,
      });
      const out = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(out.error || r.statusText);
      toast("Cover chosen: File puts it in", "good");
    } catch (e) {
      toast(`Couldn't use that image: ${errorText(e)}`, "bad", 8000);
    }
    st.busy.delete(item.id);
    load();
  };
  input.click();
}

// the library's copy to the Trash, this one in its place (filed as it is: its own tags and names)
const replace = (item) =>
  act(item, "file", { as_it_is: true, replace: true }, (r) => {
    toast(`Replaced ${r.folder}; the old copy is in the Trash`);
    st.changed?.();
  });

const file = (item, asItIs = false) =>
  act(item, "file", { as_it_is: asItIs }, (r) => {
    toast(
      `Filed in ${r.folder}${r.problems?.length ? ` (${plural(r.problems.length, "thing")} to look at)` : ""}`,
      r.problems?.length ? "bad" : "",
    );
    st.changed?.();
  });

async function fileAll() {
  try {
    const r = await api("/inbox/file-all", { method: "POST" });
    toast(
      r.filed.length
        ? `Filed ${plural(r.filed.length, "album")}${r.problems.length ? `; ${r.problems.length} couldn't be` : ""}`
        : "Nothing was ready to file",
      r.problems.length ? "bad" : "",
    );
    if (r.filed.length) st.changed?.();
  } catch (e) {
    toast(errorText(e), "bad");
  }
  load();
}

// ---- one album ---------------------------------------------------------------------------------------------------------
const MIN_SCORE = 0.6;
const SCORE = (s) => `${Math.round((s || 0) * 100)}%`;
const FIELD = {
  albumartist: "Album artist",
  album: "Album",
  date: "Date",
  originaldate: "Original date",
  genre: "Genre",
  label: "Label",
  catalog: "Catalogue no.",
  title: "Title",
  artist: "Artist",
  track: "Track",
  disc: "Disc",
  releasetype: "Type",
  mb_release_id: "MusicBrainz release",
  mb_releasegroup_id: "MusicBrainz release group",
  mb_albumartist_id: "MusicBrainz artist",
  mb_track_id: "MusicBrainz track",
  mb_artist_id: "MusicBrainz artist",
};
const said = (v) => (v === "" || v == null ? "(empty)" : String(v));

function checks(item) {
  const out = [];
  out.push(
    item.damaged?.length
      ? h(
          "span.qual.lossy",
          { title: item.damaged.map((d) => `${d.file}: ${d.detail}`).join("\n") },
          h("span.dot"),
          `${plural(item.damaged.length, "damaged song")}`,
        )
      : h("span.qual.good", h("span.dot"), "No damage"),
  );
  const cd = item.cd || {};
  if (cd.verdict === "match")
    out.push(h("span.qual.good", { title: cd.detail }, h("span.dot"), "CD: matches other rips"));
  else if (cd.verdict === "no-match")
    out.push(h("span.qual.warn", { title: cd.detail }, h("span.dot"), "CD: no match among other rips"));
  else if (cd.verdict === "offline") out.push(h("span.qual", { title: cd.detail }, h("span.dot"), "CD check: offline"));
  const lou = item.loudness || {};
  if (typeof lou.gain === "number")
    out.push(
      h(
        "span.qual",
        { title: `${lou.lufs?.toFixed?.(1)} LUFS` },
        h("span.dot"),
        `ReplayGain ${lou.gain.toFixed(2)} dB`,
      ),
    );
  else if (lou.error) out.push(h("span.qual.warn", { title: lou.error }, h("span.dot"), "Loudness not measured"));
  const cover = item.cover || {};
  out.push(
    cover.chosen
      ? h("span.qual.good", h("span.dot"), "Cover chosen")
      : cover.has
        ? h("span.qual.good", h("span.dot"), "Cover")
        : cover.found
          ? h("span.qual.good", h("span.dot"), "Cover found")
          : h("span.qual.warn", h("span.dot"), "No cover"),
  );
  return h("div.inbox-checks.row", ...out);
}

function proposal(item) {
  const p = item.proposal;
  // a match under 60 % isn't worth offering
  const others = (item.matches || []).filter((m) => m.release_id !== p?.release_id && (m.score || 0) >= MIN_SCORE);
  const tidy = item.tidy || [];
  if (!p) {
    return h(
      "div.inbox-match",
      h(
        "p.small",
        { title: item.mb_error || "" },
        item.mb_error
          ? "MusicBrainz didn't answer."
          : others.length
            ? "No close match: pick one below."
            : item.matches?.length
              ? "No close match on MusicBrainz."
              : "Not on MusicBrainz.",
      ),
      others.length ? matchList(item, others) : null,
    );
  }
  const changes = p.changes || [];
  const open = st.open.has(item.id);
  const rows = open ? changes : changes.slice(0, 6);
  return h(
    "div.inbox-match",
    h(
      "div.row",
      h("b.grow.ellipsis", `${p.artist} – ${p.title}`),
      h("span.small.muted", [p.date, p.formats].filter(Boolean).join(" · ")),
      h("span.small", { title: (p.reasons || []).join("\n") }, SCORE(p.score)),
      h(
        "button.btn.ghost.sm",
        {
          type: "button",
          disabled: st.busy.has(item.id),
          onclick: () => act(item, "use", { release_id: "" }),
          title: "Keep its own tags",
        },
        "Not this one",
      ),
    ),
    p.reasons?.length ? h("p.small.muted", p.reasons.slice(0, 3).join(" · ")) : null,
    p.warnings?.length ? h("p.small.clean-bad", p.warnings.join(" · ")) : null,
    changes.length
      ? h(
          "ul.clean-list",
          ...rows.map((c) =>
            h(
              "li.clean-change",
              h(
                "span.small.muted.ellipsis",
                c.scope === "track" ? `${FIELD[c.field] || c.field} · ${c.source}` : FIELD[c.field] || c.field,
              ),
              h("span.ellipsis.muted", { title: said(c.old) }, said(c.old)),
              icon("forward"),
              h("span.ellipsis", { title: said(c.new) }, said(c.new)),
            ),
          ),
          changes.length > 6
            ? h(
                "li",
                h(
                  "button.btn.ghost.sm",
                  {
                    type: "button",
                    onclick: () => {
                      open ? st.open.delete(item.id) : st.open.add(item.id);
                      render();
                    },
                  },
                  open ? "Fewer" : `All ${changes.length} changes`,
                ),
              )
            : null,
        )
      : h("p.small", "Tags already match."),
    tidy.length
      ? h(
          "p.small.muted",
          `+ ${plural(tidy.length, "tag")} tidied (${[...new Set(tidy.map((c) => TIDY[c.rule] || c.rule))].join(", ")})`,
        )
      : null,
    others.length
      ? h("details.inbox-others", h("summary.small", `Other releases (${others.length})`), matchList(item, others))
      : null,
  );
}

function matchList(item, matches) {
  return h(
    "ul.clean-list",
    ...matches.map((m) =>
      h(
        "li.clean-change",
        h("span.ellipsis", `${m.artist} – ${m.title}`),
        h("span.small.muted.ellipsis", [m.date, m.country, m.formats, m.label].filter(Boolean).join(" · ")),
        h("span.small", { title: (m.reasons || []).join("\n") }, SCORE(m.score)),
        h(
          "button.btn.secondary.sm",
          {
            type: "button",
            disabled: st.busy.has(item.id),
            onclick: () => act(item, "use", { release_id: m.release_id }),
          },
          "Use",
        ),
      ),
    ),
  );
}

function card(item) {
  const busy = st.busy.has(item.id);
  const head = h(
    "div.inbox-head.row",
    // asked for only when there is one
    item.cover?.has || item.cover?.found
      ? h("img.inbox-cover", {
          src: url(`/inbox/${item.id}/cover`, { t: item.updated || 0 }),
          alt: "",
          loading: "lazy",
          onerror: (e) => {
            e.target.replaceWith(h("span.inbox-cover.inbox-nocover", icon("music")));
          },
        })
      : h("span.inbox-cover.inbox-nocover", icon("music")),
    h(
      "div.grow.inbox-name",
      h("b.ellipsis", item.proposal ? item.proposal.title : item.tags?.album || item.name),
      h("span.small.ellipsis", item.proposal ? item.proposal.artist : item.tags?.albumartist || ""),
      // the source folder's name, its full path on hover
      h(
        "span.small.muted.ellipsis",
        { title: item.from || "" },
        [
          item.format,
          item.songs ? plural(item.songs, "song") : "",
          item.from
            ? `from ${item.from
                .replace(/[\\/]+$/, "")
                .split(/[\\/]/)
                .pop()}`
            : "",
        ]
          .filter(Boolean)
          .join(" · "),
      ),
    ),
  );
  if (item.state === "new" || item.state === "preparing") {
    return h(
      "li.inbox-card",
      head,
      h(
        "div.inbox-body.small.muted",
        item.state === "preparing" ? "Checking…" : st.preparing ? "Waiting…" : "Not checked",
      ),
    );
  }
  if (item.state === "failed") {
    return h(
      "li.inbox-card",
      head,
      h(
        "div.inbox-body",
        h("p.small.clean-bad", `Check failed: ${item.error || "unknown"}`),
        h(
          "div.row",
          h("span.grow"),
          h(
            "button.btn.ghost.sm",
            { type: "button", disabled: busy, onclick: () => act(item, "remove", {}, () => toast("Not added")) },
            icon("trash"),
            "Don't add",
          ),
          h(
            "button.btn.secondary.sm",
            { type: "button", disabled: busy, onclick: () => act(item, "again") },
            "Look again",
          ),
        ),
      ),
    );
  }
  if (item.duplicate) return h("li.inbox-card.inbox-dup", head, duplicate(item, busy));
  return h(
    "li.inbox-card",
    head,
    h(
      "div.inbox-body",
      h("p.small.inbox-target", h("span.muted", "Goes to "), h("span.mono", item.target || "…")),
      checks(item),
      proposal(item),
      // what the two ways of filing do, said on the screen, not only in their tooltips, tersely
      h(
        "p.small.muted.inbox-file-note",
        `File: ${item.proposal ? "tags, " : ""}ReplayGain, cover, names · File as it is: unchanged`,
      ),
      h(
        "div.row.inbox-actions",
        h(
          "button.btn.ghost.sm",
          { type: "button", disabled: busy, onclick: () => act(item, "remove", {}, () => toast("Not added")) },
          icon("trash"),
          "Don't add",
        ),
        h("button.btn.ghost.sm", { type: "button", disabled: busy, onclick: () => act(item, "again") }, "Look again"),
        h(
          "button.btn.ghost.sm",
          {
            type: "button",
            disabled: busy,
            onclick: () => chooseCover(item),
            title: "A JPEG or PNG on this computer; File puts it in",
          },
          icon("upload"),
          item.cover?.chosen ? "Another cover" : "Choose cover",
        ),
        h("span.grow"),
        h(
          "button.btn.secondary.sm",
          { type: "button", disabled: busy, onclick: () => file(item, true), title: "Move it in unchanged" },
          "File as it is",
        ),
        h(
          "button.btn.primary.sm",
          {
            type: "button",
            disabled: busy,
            onclick: () => file(item),
            title: "Write tags, ReplayGain, cover and names; move it in",
          },
          busy ? h("span.spinner") : null,
          "File",
        ),
      ),
    ),
  );
}

// an album the library already has: where, how good each copy is, and only Remove (or Replace, when this one is
// better). A copy that looks better but isn't says why, in Check quality's words.
function duplicate(item, busy) {
  const d = item.duplicate;
  const theirs = [d.artist, d.album].filter(Boolean).join(" – ");
  const asking = st.asking === item.id;
  const remove = h(
    d.better ? "button.btn.secondary.sm" : "button.btn.primary.sm",
    { type: "button", disabled: busy, onclick: () => act(item, "remove", {}, () => toast("Not added")) },
    busy ? h("span.spinner") : null,
    "Don't add",
  );
  return h(
    "div.inbox-body",
    h("p.inbox-dup-head", h("b", d.better ? "Better than your copy" : "Already in your library")),
    h("p.small", h("span.muted", `${theirs || "This album"} is in `), h("span.mono", d.folder)),
    h(
      "p.small",
      [`Library: ${withUnits(d.format) || "?"} · this: ${withUnits(item.format) || "?"}`, d.why]
        .filter(Boolean)
        .join(" · "),
    ),
    asking
      ? h(
          "div.row.inbox-actions",
          h("span.small.grow", "Your copy in ", h("span.mono", d.folder), " goes to the Trash."),
          h(
            "button.btn.secondary.sm",
            {
              type: "button",
              disabled: busy,
              onclick: () => {
                st.asking = "";
                render();
              },
            },
            "Cancel",
          ),
          h(
            "button.btn.primary.sm",
            {
              type: "button",
              disabled: busy,
              onclick: () => {
                st.asking = "";
                replace(item);
              },
            },
            busy ? h("span.spinner") : null,
            "Replace",
          ),
        )
      : h(
          "div.row.inbox-actions",
          h("span.grow"),
          d.better
            ? h(
                "button.btn.primary.sm",
                {
                  type: "button",
                  disabled: busy,
                  onclick: () => {
                    st.asking = item.id;
                    render();
                  },
                },
                "Replace your copy",
              )
            : null,
          remove,
        ),
  );
}

// ---- the step ----------------------------------------------------------------------------------------------------------
export function render() {
  const el = st.el;
  if (!shown()) return;
  const items = st.items || [];
  const ready = items.filter((x) => x.state === "ready" && x.proposal && !x.duplicate).length;
  const at = el.querySelector(".inbox-scroll")?.scrollTop || 0;
  const head = h(
    "div.row.files-file-head",
    h(
      "span.mono-label.grow",
      st.items ? `File into your library · ${plural(items.length, "album")}` : "File into your library",
    ),
    h(
      "button.btn.primary.sm",
      { type: "button", disabled: !ready, onclick: fileAll, title: "File every album with a close match" },
      ready ? `File ${plural(ready, "matched album")}` : "File matched albums",
    ),
  );
  const p = st.progress;
  const working = st.preparing
    ? h(
        "div.note-box.row.small",
        h("span.spinner"),
        h(
          "span.grow.ellipsis",
          `Checking ${p?.folder || "new albums"}${p?.step ? ` · ${STEP[p.step] || p.step}` : ""}`,
        ),
      )
    : null;
  if (st.error) return clear(el, h("div.empty", icon("alert"), h("b", "Couldn't read the albums to file"), st.error));
  const body = !st.items
    ? h("div.empty.report-wait", h("b", "Reading…"), h("div.progress.indeterminate", h("i")))
    : h("ul.inbox-list", ...items.map(card));
  // one scroll for the step, its head included
  clear(el, h("div.inbox-scroll.scroll", head, working, body));
  const list = el.querySelector(".inbox-scroll");
  if (list && at) list.scrollTop = at;
}

const STEP = {
  copy: "copying",
  duplicate: "duplicates",
  damage: "damage",
  musicbrainz: "MusicBrainz",
  cd: "CD check",
  loudness: "loudness",
  album: "starting",
};
const TIDY = {
  feat: "guests",
  spaces: "spaces",
  caps: "capitals",
  spelling: "spelling",
  junk: "notes",
  sort: "sort names",
};
