"""The static UI files: the redesign's foundations (the phone app's Albums, Artists and Playlists, the playing display,
contrast, focus and the type scale) must hold, and nothing of flacmn's Album Search or Case Art may be left behind."""

import re
import unittest
from pathlib import Path

from tests.helpers import flat

STATIC = Path(__file__).resolve().parents[1] / "libmn" / "gui" / "static"


class Redesign(unittest.TestCase):
    def setUp(self):
        self.page = (STATIC / "index.html").read_text(encoding="utf-8")
        self.css = (STATIC / "app.css").read_text(encoding="utf-8")

    def test_the_phone_apps_places_send_to_app_and_just_flacmn_in_the_top_bar(self):
        tabs = re.findall(r'class="tab[^"]*" data-view="(\w+)"', self.page)
        # Add music: owner, 2026-10-27; Health check a tab of its own: the curation-first design, owner, 2026-11-02;
        # Connections back: owner, 2026-10-30; off the screen until it's worked through; back again with the matrix
        # rebuilt from the d128 credit embeddings; off again
        self.assertEqual(tabs, ["albums", "artists", "playlists", "add", "send", "health", "connections"])
        self.assertIn("<title>flacmn</title>", self.page)
        self.assertNotIn(">library<", self.page, "no descriptor after the flacmn mark")
        self.assertNotIn(
            'class="pill"', (STATIC / "js" / "library.js").read_text(encoding="utf-8"), "no filtering by health"
        )

    def test_send_music_is_named_so_and_always_shown(self):
        # Send to phone, then Send Music; always shown since 2026-11-30 (its key, send_to_phone, kept true:
        # tests/test_settings_page.py)
        self.assertIn('data-view="send" hidden>Send Music</button>', self.page)
        settings = (STATIC / "js" / "settings.js").read_text(encoding="utf-8")
        self.assertNotIn('"Show Send Music"', settings)
        for p in (STATIC / "js").glob("*.js"):
            self.assertNotIn("Send to app", p.read_text(encoding="utf-8"), p.name)

    def test_connections_is_the_standalone_app_in_its_tab(self):
        # owner, 2026-12-02: the standalone Connections app folded into the desktop's Connections tab; one module for both
        page = (STATIC / "index.html").read_text(encoding="utf-8")
        self.assertIn('data-view="connections"', page)
        self.assertIn('id="view-connections"', page)
        self.assertIn('href="/static/connections.css"', page)
        main = (STATIC / "js" / "main.js").read_text(encoding="utf-8")
        self.assertIn('from "./connections.js"', main)
        self.assertIn('if (view === "connections") showConnections();', main)
        js = (STATIC / "js" / "connections.js").read_text(encoding="utf-8")
        for name in ("mount", "show", "setFilter"):
            self.assertRegex(js, rf"export function {name}\b", name)
        self.assertIn('"Shared Credits"', js)
        self.assertIn('"Discover"', js)
        # a person's name is a Wikipedia search in the user's browser, no lookup here
        self.assertIn("en.wikipedia.org/w/index.php?search=", js)
        self.assertNotIn("/connlab/wiki", js)
        # it follows the music folder: no picker, Add albums or Start over; no rank or "no path" line
        for gone in (
            '"Start over"',
            '"Add albums"',
            '"Change…"',
            "Credit embeddings: rank",
            "No path through people within",
        ):
            self.assertNotIn(gone, js)
        self.assertIn('api("/connlab/sync")', js)
        self.assertIn('"Loading shop links"', js)  # every result's links asked ahead
        self.assertIn("const PRIO = { rows: 0, connections: 1, deep: 2 };", js)
        self.assertNotIn("document.getElementById", js)  # it builds its own markup in the tab
        lab = STATIC.parent.parent / "connectionslab" / "static"
        self.assertIn("/static/js/connections.js", (lab / "page.js").read_text(encoding="utf-8"))
        self.assertFalse((lab / "connlab.js").exists())

    def test_the_deck_is_always_offered(self):
        # a toggle off by default, then always on: Send Music still asks show_deck, which the settings keep true
        from libmn.gui.settings import Settings

        self.assertTrue(Settings().show_deck)
        settings = (STATIC / "js" / "settings.js").read_text(encoding="utf-8")
        self.assertNotIn("show_deck", settings)
        self.assertIn('deckOn || k !== "deck"', (STATIC / "js" / "sendmusic.js").read_text(encoding="utf-8"))

    def test_the_player_has_up_next_media_keys_a_ready_next_song_and_a_wav_fallback(self):
        player = (STATIC / "js" / "player.js").read_text(encoding="utf-8")
        for name in (
            "playNext",
            "addToQueue",
            "removeUpNext",
            "moveUpNext",
            "clearUpNext",
            "hasNext",
            "setShuffle",
        ):
            self.assertRegex(player, rf"export (function|const) {name}\b", name)
        self.assertIn("navigator.mediaSession", player)
        self.assertIn("audio.setNext(", player)  # the next song is read while this one plays
        engine = (STATIC / "js" / "engine.js").read_text(encoding="utf-8")
        self.assertIn('"/audio/pcm"', engine)  # gapless: one worklet plays both (2026-12-09)
        self.assertIn('registerProcessor("flacmn-pcm"', (STATIC / "js" / "pcm-worklet.js").read_text(encoding="utf-8"))
        self.assertIn("wav: true", engine)  # without a worklet: what the window can't decode as WAV
        np = (STATIC / "js" / "nowplaying.js").read_text(encoding="utf-8")
        self.assertIn('icon("upnext")', np)  # Up Next: an icon on the card
        self.assertNotIn("new Scope(", np)  # no Scope or XY tabs

    def test_no_internet_archive_search_or_case_art_is_left(self):
        js = {p.name: p.read_text(encoding="utf-8") for p in (STATIC / "js").glob("*.js")}
        for gone in ("search.js", "cdart.js", "queue.js", "spectrogram.js"):
            self.assertNotIn(gone, js)
        for name, text in js.items():
            for word in ("Internet Archive", "/health-check/search", "/health-check/fetch", "openSearch("):
                self.assertNotIn(word, text, name)
            self.assertNotRegex(text, r"(?<!coverart)archive\.org", name)  # the Cover Art Archive is fine

    def test_the_top_bar_has_the_playing_display_and_the_now_playing_card(self):
        self.assertIn('id="np-mini"', self.page)
        self.assertIn('id="np-pop"', self.page)

    def test_grey_text_passes_contrast_and_focus_shows(self):
        self.assertIn(
            "--text-3: #67666C;", self.css
        )  # 5.5:1 on the panels, 4.8:1 on a chosen row; #6B6A70 was 4.49:1 there
        self.assertRegex(self.css, r":focus-visible \{ outline: 2px solid var\(--primary\)")

    def test_text_sizes_come_from_the_scale(self):
        sizes = set(re.findall(r"font-size:\s*([^;]+);", self.css))
        # var(--mark-em): a word set at a logo's own scale beside it (Deck, studio), not text
        loose = {s for s in sizes if not s.startswith(("var(--fs-", "var(--mark-em)"))}
        self.assertTrue(
            all(float(s.rstrip("px")) <= 10 for s in loose), f"sizes off the scale: {loose}"
        )  # only tiny badges


class PageCopy(unittest.TestCase):
    """Add Music, Send Music, Settings and the top bar: what each page says and shows."""

    def js(self, name):
        return (STATIC / "js" / name).read_text(encoding="utf-8")

    def test_add_music_offers_files_and_cd_in_one_frame(self):
        add = self.js("addmusic.js")
        # the Inbox was a third from 2026-11-30; gone 2026-12-04, its filing Files' second step
        self.assertIn('const OFFERED = ["files", "cd"];', add)
        self.assertIn("frame-view", add)
        self.assertNotIn("inboxBox", add)
        self.assertNotIn(
            "Burn a CD", self.js("cd.js").split("export function mountCd")[1].split("function renderDiscCard")[0]
        )

    def test_send_music_has_the_four_destinations(self):
        send = self.js("sendmusic.js")
        for label in ('"Phone"', '"Deck"', '"Burn a CD"', '"Copy to a folder"'):
            self.assertIn(label, send)

    def test_find_covers_has_previous_and_next(self):
        health, lib = self.js("health.js"), self.js("library.js")
        # one found cover at a time, in the big cover's place with previous, next and close on it
        self.assertIn('"Previous cover" : "Next cover"', lib)
        self.assertIn('"aria-label": "Close the cover search"', lib)
        self.assertIn("prev: at > 0", health)
        self.assertIn('"Find covers"', health)
        self.assertIn('"Use this cover"', health)
        self.assertNotIn('"More covers"', health)

    def test_the_album_tools_are_on_its_wash(self):
        lib = self.js("library.js")
        for fn in ("function editTags", "async function audioReport", "function addPressing"):
            body = lib.split(fn)[1][:400]
            self.assertIn("albumWash(folder)", body, fn)


class AlbumCards(unittest.TestCase):
    """Albums as cover cards, most listened first; an album fills the window on its wash, top bar included
    ."""

    def setUp(self):
        static = Path(__file__).resolve().parents[1] / "libmn" / "gui" / "static"
        self.lib = (static / "js" / "library.js").read_text(encoding="utf-8")
        self.main = (static / "js" / "main.js").read_text(encoding="utf-8")
        self.css = (static / "app.css").read_text(encoding="utf-8")
        self.html = (static / "index.html").read_text(encoding="utf-8")

    def test_albums_is_a_grid_of_cards_a_to_z_without_ranks(self):
        self.assertIn("ul.album-grid", self.lib)
        self.assertIn("button.album-card", self.lib)
        self.assertIn("repeat(auto-fill, minmax(200px, 1fr))", self.css)
        # A to Z with no rank, Albums and Artists alike
        self.assertIn(".filter((a) => !a.opened).sort(compareTitleOrder)", self.lib)
        self.assertNotIn("card-rank", self.lib)
        self.assertNotIn("card-rank", (STATIC / "js" / "artists.js").read_text(encoding="utf-8"))
        self.assertNotIn("mostListened", self.lib)
        self.assertNotIn("list-row.band", self.lib)
        self.assertIn("px: String(px)", self.lib)

    def test_an_album_fills_the_window_on_its_wash_top_bar_included(self):
        self.assertIn('paintPage("view-albums", pageColour)', self.lib)
        self.assertIn("page-open", self.lib)
        self.assertIn("← Albums", self.lib)
        self.assertIn("body.page-wash .tab.active { background: var(--on); color: var(--wash); }", self.css)
        self.assertIn("repaint()", self.main)
        self.assertIn("albumsGrid()", self.main)

    def test_the_logo_takes_the_ink(self):
        self.assertIn('<span class="logo" role="img" aria-label="flacmn">', self.html)
        self.assertIn("mask: url(/static/logo.svg)", self.css)

    def test_artists_and_playlists_have_the_same_layout(self):
        static = Path(__file__).resolve().parents[1] / "libmn" / "gui" / "static" / "js"
        for name, back in (("artists.js", "← Artists"), ("playlists.js", "← Playlists")):
            js = (static / name).read_text(encoding="utf-8")
            self.assertIn("ul.album-grid", js, name)
            self.assertIn("button.album-card", js, name)
            self.assertIn(back, js, name)
            self.assertIn("page-open", js, name)
        self.assertIn('paintPage("view-artists"', (static / "artists.js").read_text(encoding="utf-8"))
        self.assertIn("artistsGrid()", self.main)
        self.assertIn("playlistsGrid()", self.main)


class AddMusicCopy(unittest.TestCase):
    def test_each_source_says_what_happens_to_its_recording(self):
        """A digital input has no sides: its empty state must not say "Each side is saved as it plays"."""
        js = (STATIC / "js" / "addmusic.js").read_text(encoding="utf-8")
        self.assertIn("The recording is saved as it arrives", js)
        self.assertNotIn('"Each side is saved as it plays', js)


class Modules(unittest.TestCase):
    def test_every_script_parses_and_its_imports_exist(self):
        """A script that doesn't parse leaves the whole window blank (one did: a name declared twice)."""
        import shutil
        import subprocess
        import tempfile

        node = shutil.which("node")
        for p in sorted((STATIC / "js").glob("*.js")):
            text = p.read_text(encoding="utf-8")
            for name in re.findall(r'from "\./([\w-]+\.js)"', text):
                self.assertTrue((p.parent / name).is_file(), f"{p.name} imports {name}")
            if node:
                with tempfile.TemporaryDirectory() as tmp:
                    copy = Path(tmp) / (p.stem + ".mjs")
                    copy.write_text(text, encoding="utf-8")
                    proc = subprocess.run([node, "--check", str(copy)], capture_output=True, text=True)
                    self.assertEqual(proc.returncode, 0, f"{p.name}: {proc.stderr.strip()}")


class HealthCheckSimpler(unittest.TestCase):
    """Health check, simpler."""

    def setUp(self):
        js = STATIC / "js"
        self.health = (js / "health.js").read_text(encoding="utf-8")
        self.main = (js / "main.js").read_text(encoding="utf-8")
        self.library = (js / "library.js").read_text(encoding="utf-8")
        self.activity = (js / "activity.js").read_text(encoding="utf-8")
        self.css = (STATIC / "app.css").read_text(encoding="utf-8")
        self.ours = self.css.split("/* ---- Health check, simpler")[1].split("/* the long-job warning")[0]

    def test_one_line_per_problem_replaces_the_groups(self):
        # owner, 2026-12-03: option A of the five Tools mockups, one line per problem with one fix for all of it
        for line in (
            '["damaged", "bad", "Damaged files"]',
            '["misnamed", "bad", "Wrong file extension"]',
            '["duplicates", "warn", "Two copies of one album"]',
            '["cover", "warn", "No cover"]',
            '["tags", "warn", "Tags missing or disagreeing"]',
        ):
            self.assertIn(line, self.health)
        self.assertNotIn('group("Fix these"', self.health)
        for batch in (
            "Rename to .${exts[0]}",
            "`Merge all ${n}`",
            "`Find covers for all ${n}`",
            '"Check these files again"',
        ):
            self.assertIn(batch, self.health)
        self.assertIn('"/health-check/rename-misnamed"', self.health)
        self.assertIn('"div.report-bar"', self.health)
        self.assertIn('"p.report-legend"', self.health)  # the bar's colours named and counted where they show
        for gone in (
            "FILTERS",
            "report-filters",
            "damageBar",
            "setMusicBrainz",
            "const LABEL =",
            "showInbox",
            "openInbox",
        ):
            self.assertNotIn(gone, self.health)
        self.assertNotIn(".report-filters", self.css)

    def test_lines_start_closed_inside_the_one_scroll(self):
        self.assertIn("open: new Set(),", self.health, "every line closed to start with")
        self.assertIn('title: "Not matched to MusicBrainz"', self.health)
        self.assertIn('title: "Low quality"', self.health)
        self.assertNotIn("details.more-checks", self.health)
        self.assertNotIn("overflow", self.ours, "no scroll box of its own")

    def test_severity_is_a_dot_and_the_words_stay_in_the_ink(self):
        self.assertNotIn("--bad-text", self.ours)
        self.assertNotIn("--red", self.ours)
        self.assertIn(".report-group-head { display: flex", self.ours)
        self.assertIn("color: var(--text)", self.ours)

    def test_the_tab_counts_attention(self):
        # albums needing attention, as Albums lists them: folders to sort apart
        self.assertIn("a.group && a.track_count && a.in_layout !== false", self.library)
        self.assertNotIn("c.albums - c.healthy", self.library)

    def test_the_damage_check_is_scan_audios(self):
        # owner, 2026-12-03: Check library is tags, covers and duplicates; Scan audio decodes (damage included)
        self.assertNotIn('also: { kind: "integrity"', self.health)
        self.assertIn('"Scan audio…"', self.health)
        scan = (STATIC / "js" / "scan.js").read_text(encoding="utf-8")
        self.assertIn('api("/audio/scan"', scan)
        self.assertIn(flat('askLong({ kind: "scan"'), flat(scan))

    def test_tools_is_a_tab_of_cards(self):
        # owner, 2026-12-02: the Tools tab; 2026-12-03: "Option A but Clean tags": Check library, Scan audio, Clean
        # tags and Even loudness each a card of its own, then Organize files
        page = (STATIC / "index.html").read_text(encoding="utf-8")
        self.assertIn(flat('data-view="health">Tools</button>'), flat(page))  # no count on the top bar
        self.assertIn(
            flat(
                '[[false, "Check library"], ["scan", "Scan audio"], ["cleanup", "Clean tags"], '
                '["loudness", "Even loudness"], ["organize", "Organize files"]]'
            ),
            flat(self.health),
        )
        self.assertNotIn("toolsMenu", self.health)
        lib = (STATIC / "js" / "library.js").read_text(encoding="utf-8")
        self.assertIn(
            flat('clear(pane, h("div.tools-page", toolsCards(), h("div.tools-main", box)));'), flat(lib)
        )  # cards on the left
        clean = (STATIC / "js" / "cleanup.js").read_text(encoding="utf-8")
        self.assertIn(flat('["tidy", "Clean tags",'), flat(clean))
        self.assertIn(flat('["loud", "Even loudness",'), flat(clean))
        self.assertIn(flat('st.open = st.panel === "loudness" ? "loud" : "tidy";'), flat(clean))

    def test_filing_is_files_second_step_and_there_is_no_inbox(self):
        # owner, 2026-12-04: "remove the inbox but keep ... the albums that were found ... then add the next step of
        # filing them into the library"
        self.assertIn(
            flat('window.addEventListener("flacmn:inbox", () => { openFiles(); show("add"); });'), flat(self.main)
        )
        files = (STATIC / "js" / "importfiles.js").read_text(encoding="utf-8")
        self.assertIn("Next: file ", files)
        self.assertIn("showFiling(filing", files)
        self.assertIn("if (!state.albums && state.waiting) return filing;", files)
        step = (STATIC / "js" / "inbox.js").read_text(encoding="utf-8")
        self.assertIn("File into your library", step)
        for gone in (
            "Open the Inbox",
            "to the Inbox",
            "In the Inbox",
            "Remove from Inbox",
            "Watch a folder",
            "inbox_watch",
        ):
            self.assertNotIn(gone, files + step)
        self.assertNotIn("/api/inbox/watch", (STATIC.parent / "server.py").read_text(encoding="utf-8"))
        self.assertNotIn("**Inbox**", (STATIC / "docs" / "using-flacmn.md").read_text(encoding="utf-8"))

    def test_unapprove_says_so_and_drops_a_stale_undo(self):
        self.assertIn("state.approvedToast?.remove();", self.health)
        self.assertIn("toast(`Back in Check library: ${what}`)", self.health)

    def test_ignore_and_ignore_all(self):
        # owner, 2026-12-01: Approve is Ignore, and each group has Ignore all, asked first
        self.assertNotIn('"Approve")', self.health)
        self.assertIn(flat('"Ignore");'), flat(self.health))
        self.assertIn(flat('confirm(`Ignore all ${plural(n, "album")}'), flat(self.health))
        self.assertIn(flat("ignoreAllButton(l.title, l.rows.map((r) => r.a))"), flat(self.health))

    def test_damaged_files_say_why_where_and_how_much(self):
        # owner, 2026-12-01: "add the details to the corrupt files to the health check"
        self.assertIn('...damagedFacts(x).map((t) => h("li", t))', self.health)
        self.assertIn("seconds affected", self.health)
        self.assertNotIn("tested ${", self.health, "no tested date (owner, 2026-12-01)")
        self.assertIn('h("ul.report-bullets"', self.health, "Details as bullets (owner, 2026-12-01)")
        self.assertIn('"Check these files again"', self.health)

    def test_quality_plot_is_the_highest_frequency_in_the_ink(self):
        q = (STATIC / "js" / "quality.js").read_text(encoding="utf-8")
        self.assertIn("getComputedStyle(canvas).color", q)
        self.assertNotIn("an MP3's is 30 dB or more", q)

    def test_a_job_row_opens_its_screen(self):
        a = (STATIC / "js" / "activity.js").read_text(encoding="utf-8")
        self.assertIn('tidy: "Clean tags"', a)
        self.assertIn('window.addEventListener("flacmn:job-open"', self.main)

    def test_tidy_tags_scrolls_once(self):
        # owner, 2026-12-01: "the scrolling is terrible on the tidy tags screen": the body is the one scroll
        c = (STATIC / "js" / "cleanup.js").read_text(encoding="utf-8")
        self.assertNotIn("clean-list.scroll", c)
        self.assertIn(".clean-body .clean-list { max-height: none; overflow: visible; }", self.css)

    def test_lossy_albums_have_nothing_more_to_check(self):
        # no "Compressed: nothing to measure" repeating the row: no button at all
        self.assertIn('act = a.lossless ? actionFor(a, { kind: "low_quality" }) : null;', self.health)
        self.assertNotIn("nothing to measure", self.health)


class DarkModeZoomAndMotion(unittest.TestCase):
    """Dark mode a whole theme, text zoom, reduced motion, the top bar with seven
    tabs, the album page, Undo on Now playing's × and the keyboard."""

    def setUp(self):
        self.css = (STATIC / "app.css").read_text(encoding="utf-8")
        self.js = {p.stem: p.read_text(encoding="utf-8") for p in (STATIC / "js").glob("*.js")}

    def test_every_colour_token_has_a_dark_value(self):
        light = re.search(r":root \{(.*?)\n\}", self.css, re.S).group(1)
        dark = re.search(r':root\[data-theme="dark"\] \{(.*?)\n\}', self.css, re.S).group(1)
        colour = {
            k for k, v in re.findall(r"(--[\w-]+):\s*([^;]+);", light) if re.match(r"\s*(#|rgb|var\(--charcoal)", v)
        }
        colour -= {"--amber", "--red", "--green", "--white", "--ink", "--paper", "--charcoal", "--text", "--primary"}
        have = set(re.findall(r"(--[\w-]+):", dark))
        self.assertFalse(colour - have, f"no dark value: {sorted(colour - have)}")
        for k in ("--surface", "--hover", "--text", "--text-2", "--text-3", "--raised", "--primary"):
            self.assertIn(k, have)

    def test_the_window_can_zoom(self):
        app = (STATIC.parent / "app.py").read_text(encoding="utf-8")
        self.assertIn("zoomable=True", app)
        self.assertIn("setPageZoom_", app)
        self.assertIn("api.set_zoom(z)", self.js["main"])

    def test_reduced_motion_stops_movement(self):
        block = self.css[self.css.index("@media (prefers-reduced-motion: reduce) {\n") :]
        for rule in (".spinner { animation: none;", ".progress.indeterminate > i { animation: none;"):
            self.assertIn(rule, block)
        self.assertIn("prefers-reduced-motion: reduce", self.js["scope"])

    def test_the_tabs_focus_ring_has_room(self):
        self.assertIn("#tabs { padding: 4px; margin: 0 -4px; }", self.css)

    def test_now_playing_stop_has_undo(self):
        self.assertIn("export function restoreNow(was)", self.js["player"])
        self.assertIn('toast("Stopped", "", 6000, { label: "Undo", fn: () => restoreNow(was) })', self.js["nowplaying"])

    def test_queue_and_playlists_from_the_keyboard(self):
        self.assertIn('"aria-label": "Move up"', self.js["nowplaying"])
        self.assertIn("e.altKey", self.js["nowplaying"])
        self.assertNotIn('h("span.btn.ghost.sm.icon-only.row-act", { role: "button"', self.js["playlists"])

    def test_play_has_its_word_and_the_server_error_is_plain(self):
        self.assertIn('h("span.btn-label", "Play")', self.js["library"])
        self.assertIn("flacmn isn't answering", self.js["api"])
        self.assertIn("if (notAnswering(e)) return NOT_ANSWERING;", self.js["ui"])

    def test_documentation_at_the_brands_measure(self):
        self.assertIn(".doc-body { max-width: 62ch; }", self.css)

    def test_albums_can_be_ticked_and_sent_to_the_phone(self):
        self.assertIn('"aria-label": `Select ${a.album || a.folder}`', self.js["library"])
        self.assertIn("flacmn:send-albums", self.js["library"])
        self.assertIn("openPhone(e.detail.folders)", self.js["main"])
        self.assertIn('state.format = "medium"', self.js["sendapp"])
        self.assertIn(".pick-bar", self.css)
