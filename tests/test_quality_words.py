"""Quality words: an album's card says its quality with a dot and one word, Hi-res, Lossless or
Compressed (Mixed for lossless and compressed songs together), with the quality check's call when it is on; "Lossy" is
"Compressed" wherever it's a word on the screen, while code, JSON and the phone's protocol keep "lossy"."""

import re
import unittest
from pathlib import Path

from libmn import health, library_index
from tests.helpers import flat

STATIC = Path(__file__).resolve().parents[1] / "libmn" / "gui" / "static"


def js(name: str) -> str:
    return (STATIC / "js" / name).read_text(encoding="utf-8")


def body(source: str, name: str) -> str:
    """The text of `export function name(...) { ... }`, up to its closing brace at the start of a line."""
    m = re.search(r"export function " + name + r"\(.*?\n}\n", source, re.S)
    assert m, name
    return m.group(0)


class Mixed(unittest.TestCase):
    def entry(self, formats: dict) -> library_index.AlbumEntry:
        lossless = all(f.split(" ")[0] in library_index.LOSSLESS for f in formats)
        return library_index.AlbumEntry(folder="A/B", artist="A", album="B", formats=formats, lossless=lossless)

    def test_only_lossless_and_lossy_songs_together_are_mixed(self):
        self.assertTrue(self.entry({"FLAC 16/44.1": 9, "MP3 320": 1}).mixed)
        self.assertFalse(self.entry({"MP3 320": 5, "AAC 256": 5}).mixed, "all compressed")
        self.assertFalse(self.entry({"AAC 226": 5, "AAC 227": 5}).mixed)
        self.assertFalse(self.entry({"FLAC 16/44.1": 5, "FLAC 24/96": 5}).mixed, "all lossless")
        self.assertFalse(self.entry({"ALAC 16/44.1": 5, "FLAC 16/44.1": 5}).mixed)
        d = self.entry({"FLAC 16/44.1": 9, "MP3 320": 1}).to_dict()
        self.assertEqual((d["mixed"], d["quality"]), (True, "lossy"), "the wire keeps quality: lossy")


class CardWord(unittest.TestCase):
    """The rule lives in one function, qualityOf in ui.js, which both kinds of card and the page's Quality use."""

    def setUp(self):
        self.ui = js("ui.js")
        self.rule = body(self.ui, "qualityOf")

    def test_the_rule_in_order(self):
        lines = [
            'if (a.mixed) return { word: "Mixed", dot: "grey" };',
            'if (a.quality === "lossy" || a.verdict === "lossy_source") return { word: "Compressed", dot: "grey" };',
            'if (a.quality === "hires") {',
            'return { word: a.verdict === "padded" ? "Lossless" : "Hi-res", dot: "good" };',
            'if (a.quality === "lossless") return { word: "Lossless", dot: "good" };',
        ]
        at = [self.rule.find(line) for line in lines]
        self.assertNotIn(-1, at, self.rule)
        self.assertEqual(at, sorted(at), "mixed first, then compressed, then hi-res, then lossless")
        self.assertNotIn("a.source", self.rule, "a source (CD, Vinyl) no longer stands in for the word")

    def test_the_page_says_what_the_check_found(self):
        page = body(self.ui, "qualityWord")
        self.assertIn("qualityNote(", page)
        note = body(self.ui, "qualityNote")
        self.assertIn('"Made from an AAC file"', self.ui)
        self.assertIn('"Made from an Ogg Vorbis file"', self.ui)
        for words in (
            '"Made from a compressed file"',
            '"Upscaled from 16-bit"',
            '"Compressed"',
            "`Mixed: ${compressed} compressed and ${lossless} lossless song",
            ": sound stops at ",
        ):
            self.assertIn(words, note)
        for gone in ("Couldn't tell", "Upscaled from a CD", "lower resolution", "Real hi-res", "sound reaches"):
            self.assertNotIn(gone, note)
        self.assertIn('["Source", entry.source?.label || ""]', js("library.js"), "the source is a fact of its own")

    def test_both_cards_say_the_word_alone(self):
        for name in ("library.js", "artists.js"):
            src = js(name)
            self.assertIn("qualityOf", src, name)
            self.assertNotIn("shortFormat", src, f"{name}: no format on a card")
            self.assertNotIn("VERDICT_WORDS", src, f"{name}: no amber Not really hi-res / From an MP3 on a card")
        self.assertIn('h("span.card-fmt", h("span.state-dot." + q.dot), q.word)', js("library.js"))
        self.assertNotIn("Not really hi-res", self.ui)
        self.assertNotIn("From an MP3", self.ui)


class Compressed(unittest.TestCase):
    def test_no_lossy_word_on_the_screen(self):
        # a quality word in a string the page shows: "Lossy", "Lossy file", "lossy files go...", "3 lossy"
        word = re.compile(r"""["'`][^"'`]*\b[Ll]ossy\b(?! *\]|_)[^"'`]*["'`]""")
        allowed = {'"lossy"', "'lossy'"}
        for p in [
            *(STATIC / "js").glob("*.js"),
            STATIC / "index.html",
        ]:
            for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
                code = line.split("//")[0] if not line.lstrip().startswith("*") else ""
                hits = [m for m in word.findall(code) if m not in allowed and 'lossy"' not in m]
                # class names and identifiers are code, not words: span.qual.lossy, count("lossy")
                hits = [m for m in hits if not re.fullmatch(r"""["'`][\w.#-]*lossy[\w.#-]*["'`]""", m)]
                self.assertEqual(hits, [], f"{p.name}:{n}")

    def test_health_check_and_the_check_say_compressed(self):
        self.assertIn('f"Compressed: {what}{rate}"', Path(health.__file__).read_text(encoding="utf-8"))
        self.assertIn('return "Compressed";', js("quality.js"))
        self.assertIn(flat('case "lossy": return "Compressed";'), flat(js("ui.js")))
        self.assertIn('"Compressed" : source?.label', js("ui.js"), "Now playing's chip")
        self.assertIn('"Low quality"', js("health.js"), "Health check's filter keeps its name")


class SharedNote(unittest.TestCase):
    """One sentence for what the quality check found, the same on every screen and app."""

    def test_the_words(self):
        from libmn import decide

        cases = [
            (
                {"verdict": "lossy_source", "codec": "mp3", "cutoff_hz": 16700},
                "Made from an MP3 file: sound stops at 16.7 kHz",
            ),
            ({"verdict": "lossy_source"}, "Made from a compressed file"),
            ({"verdict": "lossy_source", "codec": "aac"}, "Made from an AAC file"),
            (
                {"verdict": "lossy_source", "codec": "vorbis", "cutoff_hz": 20000},
                "Made from an Ogg Vorbis file: sound stops at 20.0 kHz",
            ),
            ({"verdict": "padded"}, "Upscaled from 16-bit"),
            ({"verdict": "lossy"}, "Compressed"),
            ({"verdict": "lossless", "hires": True, "top_hz": 48000}, ""),
            ({"verdict": "upsampled", "cutoff_hz": 25600}, ""),
            ({"verdict": "inconclusive", "why": "cliff", "cutoff_hz": 20500}, ""),
        ]
        for q, words in cases:
            self.assertEqual(decide.note(q), words)
            self.assertEqual(health.verdict_text(q), words)


if __name__ == "__main__":
    unittest.main()
