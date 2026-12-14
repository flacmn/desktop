"""Settings and Set up a deck as the owner asked on 2026-11-30: Send Music, Playlists and the deck always shown (no
switches), the deck's title the flacmn logo and "deck", About with the licences of what ships, specmn studio's mark at
the foot, and Set up a deck asking for the SD card first, its other steps greyed and empty until one is in."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.helpers import flat

STATIC = Path(__file__).resolve().parents[1] / "libmn" / "gui" / "static"


class AlwaysOn(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.config = Path(self.tmp.name) / "config.json"
        self.env = mock.patch.dict(os.environ, {"LIBMN_CONFIG": str(self.config)})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_new_settings_show_send_music_playlists_and_the_deck(self):
        from libmn.gui.settings import Settings

        s = Settings.load()
        self.assertTrue(s.send_to_phone and s.show_playlists and s.show_deck)

    def test_a_settings_file_saved_with_them_off_shows_them(self):
        # every key was saved, so an old default can't be told from a choice: on, as the owner said
        from libmn.gui.settings import Settings

        self.config.write_text(
            json.dumps(
                {"gui": {"send_to_phone": False, "show_playlists": False, "show_deck": False, "appearance": "dark"}}
            )
        )
        s = Settings.load()
        self.assertTrue(s.send_to_phone and s.show_playlists and s.show_deck)
        self.assertEqual(s.appearance, "dark")

    def test_turning_one_off_is_accepted_and_ignored(self):
        from libmn.gui.settings import Settings

        s = Settings()
        self.assertEqual(s.update({"show_playlists": False, "send_to_phone": False, "appearance": "light"}), [])
        self.assertTrue(s.show_playlists and s.send_to_phone)
        self.assertEqual(s.appearance, "light")


class QualityCheck(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.config = Path(self.tmp.name) / "config.json"
        self.env = mock.patch.dict(os.environ, {"LIBMN_CONFIG": str(self.config)})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_off_by_default_and_an_old_file_without_it_loads(self):
        from libmn.gui.settings import Settings

        self.assertFalse(Settings.load().quality_check)
        self.config.write_text(json.dumps({"gui": {"appearance": "dark"}}))
        s = Settings.load()
        self.assertEqual((s.quality_check, s.appearance), (False, "dark"))
        self.assertEqual(s.update({"quality_check": True}), [])
        s.save()
        self.assertTrue(Settings.load().quality_check)

    def test_the_switch_and_its_words_are_on_the_settings_screen(self):
        text = (STATIC / "js" / "settings.js").read_text(encoding="utf-8")
        self.assertIn('"Quality check"', text)
        self.assertIn("Upscaled from 16-bit, or made from an MP3, AAC or Vorbis file. Only calls it's sure of.", text)
        scan = (STATIC / "js" / "scan.js").read_text(encoding="utf-8")
        self.assertIn('"Every song: damaged files. Nothing is changed."', scan, "off: damage only")


class Licences(unittest.TestCase):
    def test_every_part_has_a_licence_and_only_texts_that_are_here_are_offered(self):
        from libmn.gui import licences

        parts = licences.listing()
        names = [p["name"] for p in parts]
        for name in ("flacmn desktop", "flac", "FFmpeg (built LGPL-only)", "TeX Gyre Heros", "IBM Plex Mono", "Python"):
            self.assertIn(name, names)
        for p in parts:
            self.assertTrue(p["licence"])
            for t in p["texts"]:
                self.assertTrue(licences.path(t["id"]).is_file(), t)
        ids = {t["id"] for p in parts for t in p["texts"]}
        self.assertTrue({"apache", "notice", "third-party", "heros", "plex"} <= ids)  # in a source checkout

    def test_only_known_ids_are_read(self):
        from libmn.gui import licences

        for bad in ("../../pyproject.toml", "LICENSE", "", "apache/.."):
            self.assertIsNone(licences.path(bad))

    def test_the_routes(self):
        from fastapi.testclient import TestClient
        from libmn.gui.server import create_app
        from libmn.gui.service import App
        from libmn.gui.settings import Settings

        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.dict(
                os.environ, {"LIBMN_CONFIG": f"{tmp}/c.json", "LIBMN_CACHE": f"{tmp}/k", "LIBMN_DATA": f"{tmp}/d"}
            ),
        ):
            core = App(settings=Settings(library=f"{tmp}/Music"), mb_client=object())
            try:
                with TestClient(create_app(core, token="t")) as http:
                    http.get("/?token=t")
                    listed = http.get("/api/licences").json()
                    self.assertEqual(listed[0]["name"], "flacmn desktop")
                    r = http.get("/api/licences/apache")
                    self.assertEqual(r.status_code, 200)
                    self.assertIn("Apache License", r.text)
                    self.assertEqual(http.get("/api/licences/nothing").status_code, 404)
            finally:
                core.shutdown()


class Page(unittest.TestCase):
    def setUp(self):
        self.settings = (STATIC / "js" / "settings.js").read_text(encoding="utf-8")
        self.deck = (STATIC / "js" / "deck.js").read_text(encoding="utf-8")
        self.css = (STATIC / "app.css").read_text(encoding="utf-8")

    def test_settings_has_no_switches(self):
        for gone in ('"Show Playlists"', '"Show Send Music"', '"Show flacmn deck"', "input.switch", "sw("):
            self.assertNotIn(gone, self.settings)
        for kept in (
            '"Music folders"',
            '"Appearance"',
            '"Set up a Deck"',
            '"Tune your room"',
            '"About"',
            '"Documentation"',
        ):
            self.assertIn(kept, self.settings)

    def test_the_deck_title_is_the_logo_then_deck_and_the_foot_is_specmns_mark(self):
        self.assertIn('h("span.set-logo"', self.settings)
        # "deck" at the logo's size, on its baseline
        self.assertIn('h("span.mark-word", { "aria-hidden": "true" }, "deck")', self.settings)
        self.assertIn("line-height: 22px; transform: translateY(-.8px)", self.css)
        self.assertIn('"aria-label": "flacmn deck"', self.settings)
        self.assertIn("mask: url(/static/logo.svg)", self.css)
        self.assertIn('"aria-label": "specmn studio"', self.settings)
        self.assertIn("url(/static/specmn.svg)", self.css)
        svg = (STATIC / "specmn.svg").read_text(encoding="utf-8")
        self.assertIn('fill="currentColor"', svg)
        self.assertNotIn("<script", svg)

    def test_set_up_a_deck_asks_for_the_card_first(self):
        self.assertIn('"Insert an SD card"', self.deck)
        self.assertIn("4–512 GB", self.deck)
        self.assertIn(flat('h("fieldset.deck-rest", { disabled: !ready'), flat(self.deck))
        self.assertIn('const shown = (v) => (ready ? v : "")', self.deck)
        self.assertIn("watch(!ready)", self.deck)
        # paper and charcoal by appearance, nothing else
        self.assertIn(':root[data-theme="dark"] dialog.deck-dialog { --d-bg: #2E2E33; --d-ink: #F6F4EE;', self.css)
        self.assertIn("dialog.deck-dialog { --d-bg: #F6F4EE; --d-ink: #2E2E33;", self.css)


class Documentation(unittest.TestCase):
    """Settings › Documentation in place of the licences list: the guides ship as Markdown in
    static/docs and are read in the app; the licences stay as files beside the app and at /api/licences."""

    def setUp(self):
        self.settings = (STATIC / "js" / "settings.js").read_text(encoding="utf-8")
        self.docs = (STATIC / "js" / "docs.js").read_text(encoding="utf-8")

    def test_the_licences_list_is_gone_from_settings(self):
        for gone in ('"Licences"', "licenceText", 'api("/licences"', "url(`/licences", "lic-list"):
            self.assertNotIn(gone, self.settings)
        self.assertIn("THIRD-PARTY-NOTICES.md", self.settings, "About still says where the licences are")

    def test_every_guide_listed_is_there_with_a_title(self):
        import re

        ids = re.findall(r'id: "([a-z-]+)"', self.docs)
        self.assertEqual(ids, ["using-flacmn", "how-the-checks-work", "how-connections-work"])
        for i in ids:
            text = (STATIC / "docs" / f"{i}.md").read_text(encoding="utf-8")
            self.assertTrue(text.startswith("# "), i)

    def test_the_checks_guide_explains_the_traces_and_cites_its_sources(self):
        text = (STATIC / "docs" / "how-the-checks-work.md").read_text(encoding="utf-8")
        for words in (
            "frame grid",
            "damage check",
            "Quality check",
            "## References",
            "## How accurate it is",
            "aes2.org/publications/elibrary-page/?id=19892",
            "arxiv.org/html/2407.21545",
        ):
            self.assertIn(words, text)
        from libmn import decide

        for gone in ("Dropouts under the edge", "Couldn't tell", "Upscaled from a CD", "Real hi-res"):
            self.assertNotIn(gone, text)
        self.assertIn(f"The call needs {decide.MP3_GRID_FIRM:g}.", text, "the guide's MP3 threshold is the code's")
        self.assertIn("github.com/lieff/minimp3", text, "the ported filterbank is credited")

    def test_the_connections_guide_states_the_codes_numbers(self):
        text = (STATIC / "docs" / "how-connections-work.md").read_text(encoding="utf-8")
        from libmn.connectionslab import engine

        self.assertIn(f"nearest {engine.SCAN:,}", text, "the guide's scan is the code's")
        self.assertEqual(engine.DEEP_WANT, 10)
        self.assertIn("shows 10, then **Generate more** for 10 more", text)
        for words in (
            "Through People",
            "Similar Circles",
            "never on the phone",
            "## The machine learning",
            "Windowed ProNE",
            "64 numbers",
        ):
            self.assertIn(words, text)
        js = (STATIC / "js" / "connections.js").read_text(encoding="utf-8")
        self.assertIn(
            "COOLDOWN = [30, 60, 120, 240, 300]", js.replace("const ", ""), "the guide's waits are the code's"
        )

    def test_the_reader_builds_elements_not_html(self):
        self.assertNotIn("innerHTML", self.docs)
        self.assertIn('rel: "noopener noreferrer"', self.docs)


if __name__ == "__main__":
    unittest.main()
