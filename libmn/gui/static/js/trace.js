// The test trace's page side (libmn/gui/trace.py): while the app runs with LIBMN_TRACE set, every click, the words
// that appear on the screen after it, every toast, dialog and error in the page go to POST /api/trace, beside the
// server's own lines for every API call and event. Off (one GET and nothing more) when LIBMN_TRACE isn't set.

const SETTLE_MS = 1500; // how long after a click the words that appear are gathered as its "screen" line
const MAX = 1500; // characters of one screen change kept

let on = false;
const queue = [];
let sending = false;

function send(kind, fields) {
  if (!on) return;
  queue.push({ kind, page_t: Date.now() / 1000, ...fields });
  if (!sending) flush();
}

async function flush() {
  sending = true;
  while (queue.length) {
    const item = queue.shift();
    try {
      await fetch("/api/trace", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify(item),
        keepalive: true,
      });
    } catch {
      /* the trace never gets in the way */
    }
  }
  sending = false;
}

const squash = (s) => (s || "").replace(/\s+/g, " ").trim();

/** Where on the screen: the view shown and the nearest heading or row title above the element. */
function where(el) {
  const view = el.closest?.("[id^=view-]");
  const out = { view: view ? view.id : "" };
  const row = el.closest?.(
    "li, tr, .report-row, .album-card, .clean-bar, .card, section, details, dialog, [role=dialog]",
  );
  if (row) {
    const title = row.querySelector("h1, h2, h3, h4, b, strong, .title, summary");
    if (title) out.context = squash(title.textContent).slice(0, 120);
  }
  return out;
}

function describe(el) {
  const target =
    el.closest?.(
      "button, a, [role=button], [role=menuitem], [role=tab], [role=switch], input, select, " +
        "textarea, label, summary, .album-card, li[tabindex], [onclick]",
    ) || el;
  return {
    tag: target.tagName?.toLowerCase(),
    text: squash(target.innerText || target.value || "").slice(0, 160),
    label: target.getAttribute?.("aria-label") || target.getAttribute?.("title") || "",
    id: target.id || "",
    cls: typeof target.className === "string" ? target.className.slice(0, 120) : "",
    disabled: !!target.disabled,
    ...where(target),
  };
}

/** The words added to the screen in the SETTLE_MS after a click (new rows, panels, messages), one line. */
let gathering = null;
function gather(after) {
  if (gathering) {
    clearTimeout(gathering.timer);
    gathering.obs.disconnect();
    report(gathering);
  }
  const seen = new Set();
  const g = { after, parts: [], seen };
  g.obs = new MutationObserver((records) => {
    for (const r of records) {
      for (const n of r.addedNodes) {
        const text = squash(n.nodeType === 1 ? n.innerText : n.textContent);
        if (text && !seen.has(text)) {
          seen.add(text);
          g.parts.push(text);
        }
      }
      if (r.type === "characterData") {
        const text = squash(r.target.textContent);
        if (text && !seen.has(text)) {
          seen.add(text);
          g.parts.push(text);
        }
      }
    }
  });
  g.obs.observe(document.body, { childList: true, subtree: true, characterData: true });
  g.timer = setTimeout(() => {
    g.obs.disconnect();
    report(g);
    gathering = null;
  }, SETTLE_MS);
  gathering = g;
}
function report(g) {
  // a part inside a longer part is said once
  const parts = g.parts.filter((p, i) => !g.parts.some((q, j) => j !== i && q.length > p.length && q.includes(p)));
  const text = parts.join(" ¦ ");
  if (text) send("screen", { after: g.after, text: text.length > MAX ? text.slice(0, MAX) + "…" : text });
}

export async function startTrace() {
  try {
    const r = await fetch("/api/trace");
    on = !!(await r.json()).enabled;
  } catch {
    on = false;
  }
  if (!on) return;

  document.addEventListener(
    "click",
    (e) => {
      const d = describe(e.target);
      send("click", d);
      gather(d.text || d.label || d.tag);
    },
    true,
  );
  document.addEventListener(
    "change",
    (e) => {
      const t = e.target;
      send("change", {
        ...describe(t),
        value: t.type === "checkbox" || t.type === "radio" ? t.checked : String(t.value).slice(0, 200),
      });
    },
    true,
  );
  document.addEventListener(
    "keydown",
    (e) => {
      if (["Enter", "Escape"].includes(e.key)) send("key", { key: e.key, ...describe(e.target) });
    },
    true,
  );

  // toasts, dialogs and "working" banners, whenever they appear
  new MutationObserver((records) => {
    for (const r of records)
      for (const n of r.addedNodes) {
        if (n.nodeType !== 1) continue;
        if (n.matches(".toast")) send("toast", { text: squash(n.innerText), cls: n.className });
        else if (n.matches("dialog, [role=dialog], [role=alertdialog], .modal, .ask-long, .working-box"))
          send("dialog", { text: squash(n.innerText).slice(0, MAX), cls: n.className });
      }
  }).observe(document.body, { childList: true, subtree: true });

  for (const name of ["confirm", "alert", "prompt"]) {
    const real = window[name].bind(window);
    window[name] = (msg, ...rest) => {
      const answer = real(msg, ...rest);
      send("dialog", { box: name, text: String(msg), answer });
      return answer;
    };
  }
  window.addEventListener("error", (e) =>
    send("page-error", {
      message: e.message,
      source: e.filename,
      line: e.lineno,
      stack: e.error && e.error.stack ? String(e.error.stack).slice(0, 2000) : "",
    }),
  );
  window.addEventListener("unhandledrejection", (e) =>
    send("page-error", {
      message: String((e.reason && e.reason.message) || e.reason),
      stack: e.reason && e.reason.stack ? String(e.reason.stack).slice(0, 2000) : "",
    }),
  );
  for (const level of ["error", "warn"]) {
    const real = console[level].bind(console);
    console[level] = (...args) => {
      real(...args);
      send("console", {
        level,
        text: args
          .map((a) => (a && a.stack ? a.stack : String(a)))
          .join(" ")
          .slice(0, 2000),
      });
    };
  }
  send("page", { event: "loaded", url: location.pathname, width: innerWidth, height: innerHeight });
}
