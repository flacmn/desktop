// Settings › Documentation: the guides in static/docs/*.md, read in the app. A small Markdown reader builds the page
// from elements (h, never parsed as HTML): # headings, paragraphs, - and 1. lists, | tables |, **bold**, *italic*,
// `code`, [text](url) and <url> links, which open outside the app.

import { h } from "./ui.js";

export const DOCS = [
  { id: "using-flacmn", title: "Using flacmn", sub: "Setting up, browsing, fixing, adding and sending music" },
  {
    id: "how-the-checks-work",
    title: "How the file checks work",
    sub: "Scan audio and Check library, with references",
  },
  {
    id: "how-connections-work",
    title: "How Connections works",
    sub: "Shared Credits, Discover and the credit embeddings",
  },
];

export async function readDoc(id) {
  if (!DOCS.some((d) => d.id === id)) throw new Error("no such guide");
  const r = await fetch(`/static/docs/${id}.md`);
  if (!r.ok) throw new Error("Couldn't read this guide.");
  return r.text();
}

// ---- inline: **bold**, *italic*, `code`, [text](url), <url> ---------------------------------------------------------
const INLINE = /(\*\*([^*]+)\*\*|\*([^*]+)\*|`([^`]+)`|\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)|<(https?:\/\/[^>\s]+)>)/g;

function link(text, href) {
  return h("a.doc-link", { href, target: "_blank", rel: "noopener noreferrer" }, text);
}

export function inline(text) {
  const out = [];
  let last = 0;
  for (const m of text.matchAll(INLINE)) {
    if (m.index > last) out.push(text.slice(last, m.index));
    if (m[2]) out.push(h("b", m[2]));
    else if (m[3]) out.push(h("i", m[3]));
    else if (m[4]) out.push(h("code", m[4]));
    else if (m[5]) out.push(link(m[5], m[6]));
    else if (m[7]) out.push(link(m[7], m[7]));
    last = m.index + m[0].length;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}

// ---- blocks ---------------------------------------------------------------------------------------------------------
const cells = (line) =>
  line
    .trim()
    .replace(/^\||\|$/g, "")
    .split("|")
    .map((c) => c.trim());

export function render(md) {
  const lines = md.replace(/\r\n?/g, "\n").split("\n");
  const out = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) {
      i++;
      continue;
    }
    const head = /^(#{1,3})\s+(.*)$/.exec(line);
    if (head) {
      out.push(h(`h${head[1].length + 1}.doc-h${head[1].length}`, ...inline(head[2]))); // # is the page's h2
      i++;
      continue;
    }
    if (/^\s*[-*]\s+/.test(line) || /^\s*\d+\.\s+/.test(line)) {
      const ordered = /^\s*\d+\./.test(line);
      const items = [];
      while (i < lines.length && (ordered ? /^\s*\d+\.\s+/ : /^\s*[-*]\s+/).test(lines[i])) {
        items.push(h("li", ...inline(lines[i].replace(/^\s*([-*]|\d+\.)\s+/, ""))));
        i++;
      }
      out.push(h(ordered ? "ol.doc-list" : "ul.doc-list", ...items));
      continue;
    }
    if (line.trim().startsWith("|") && /^\s*\|?\s*:?-{3,}/.test(lines[i + 1] || "")) {
      const headRow = cells(line);
      i += 2;
      const rows = [];
      while (i < lines.length && lines[i].trim().startsWith("|")) rows.push(cells(lines[i++]));
      out.push(
        h(
          "div.doc-table-wrap",
          h(
            "table.doc-table",
            h("thead", h("tr", ...headRow.map((c) => h("th", ...inline(c))))),
            h("tbody", ...rows.map((r) => h("tr", ...r.map((c) => h("td", ...inline(c)))))),
          ),
        ),
      );
      continue;
    }
    const para = [];
    while (i < lines.length && lines[i].trim() && !/^(#{1,3}\s|\s*[-*]\s|\s*\d+\.\s|\s*\|)/.test(lines[i]))
      para.push(lines[i++].trim());
    out.push(h("p", ...inline(para.join(" "))));
  }
  return out;
}
