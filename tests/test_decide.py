"""Measure, then decide (decide.py): album verdicts, the suggested formats and their reasons, and fitting the phone's
room."""

import unittest

from libmn import decide

PASS = {"verdict": "PASS"}
LOSSY = {"verdict": "LIKELY_LOSSY", "cutoff_hz": 16000}  # a cliff alone: no call
UPS = {"verdict": "UPSAMPLED", "cutoff_hz": 22050}  # a spectral cliff: no call
AAC = {"verdict": "PASS", "grid": [{"codec": "aac", "contrast": 23}], "mp3_grid": []}
MP3 = {"verdict": "SUSPECT", "grid": [], "mp3_grid": [{"contrast": 60}]}
DROPOUTS = {"verdict": "LIKELY_LOSSY", "cutoff_hz": 16000, "grid": [], "mp3_grid": [], "dropouts": 0.3}


class Verdicts(unittest.TestCase):
    def test_each_verdict(self):
        q = decide.album_quality
        self.assertEqual(q(True, False, [])["verdict"], "lossy")
        self.assertEqual(q(False, False, [None, None])["verdict"], "unchecked")
        self.assertEqual(q(False, False, [PASS, PASS, PASS])["verdict"], "none", "no 'lossless' claim")
        mp3 = q(False, False, [MP3, PASS, PASS])
        self.assertEqual((mp3["verdict"], mp3["codec"], mp3["by"]), ("lossy_source", "mp3", "grid"))
        self.assertEqual(mp3["detail"], "Made from an MP3 file")
        self.assertEqual(q(False, True, [PASS, PASS], [(24, 16), (24, 16)])["verdict"], "padded")
        self.assertEqual(q(False, True, [PASS, PASS], [(24, 24), (24, 16)])["verdict"], "none")

    def test_dropped_calls_say_nothing(self):
        """A cliff, dropouts and a check made before codec grids give no verdict, however sure they once sounded."""
        q = decide.album_quality
        for checks in ([LOSSY] * 3, [UPS] * 3, [DROPOUTS] * 3, [{"verdict": "INCONCLUSIVE"}]):
            self.assertEqual(q(False, True, checks)["verdict"], "none", checks)
        self.assertEqual(decide.track_verdict(DROPOUTS)["verdict"], "unknown")
        self.assertEqual(decide.track_verdict(UPS)["verdict"], "unknown")
        steady = {
            **PASS,
            "grid": [],
            "windows": [{"cutoff_hz": 19900, "step_db": 20, "flag": "suspect"}] * 3,
            "sample_rate": 44100,
        }
        self.assertEqual(decide.track_verdict(steady)["verdict"], "unknown", "a steady cliff alone")

    def test_decisive(self):
        """Any song made from a codec (its grid) makes the album one; a song that can't be measured decides nothing."""
        q = decide.album_quality
        one = q(False, False, [AAC, PASS, PASS])
        self.assertEqual((one["verdict"], one["songs"], one["of"], one["codec"]), ("lossy_source", 1, 3, "aac"))
        self.assertIsNone(q(False, False, [AAC, MP3])["codec"], "two codecs: none named")
        self.assertEqual(q(False, True, [AAC], [(24, 16)])["verdict"], "lossy_source", "a lossy source before padded")

    def test_each_song_gets_one_call(self):
        t = decide.track_verdict
        self.assertEqual(t(PASS)["verdict"], "unknown")
        self.assertEqual(t(AAC), {"verdict": "lossy_source", "cutoff_hz": None, "codec": "aac", "by": "grid"})
        self.assertEqual(t(MP3)["codec"], "mp3")
        self.assertEqual(t(PASS, lossy_file=True)["verdict"], "lossy")
        self.assertEqual(t(None)["verdict"], "unchecked")
        self.assertEqual(t({"verdict": "INCONCLUSIVE"})["why"], "quiet")
        # the cut-off is said beside a grid call
        w = lambda fc, db: {"cutoff_hz": fc, "step_db": db, "flag": "suspect"}
        both = t({**MP3, "windows": [w(19950, 48), w(20100, 51)]})
        self.assertEqual((both["verdict"], both["cutoff_hz"]), ("lossy_source", 20025))

    def test_a_kept_verdict_of_a_dropped_kind_is_not_stated(self):
        s = decide.stated
        self.assertTrue(s({"verdict": "padded"}))
        self.assertTrue(s({"verdict": "lossy_source", "codec": "mp3"}))
        self.assertTrue(s({"verdict": "lossy_source", "by": "grid"}))
        for old in (
            {"verdict": "lossy_source"},
            {"verdict": "upsampled"},
            {"verdict": "lossless"},
            {"verdict": "inconclusive"},
        ):
            self.assertFalse(s(old), old)
        self.assertEqual(decide.shown({"verdict": "upsampled", "detail": "x"}, True)["verdict"], "unchecked")
        self.assertEqual(decide.shown({"verdict": "padded"}, False)["verdict"], "unchecked", "off: nothing")
        self.assertEqual(decide.shown({"verdict": "lossy"}, False)["verdict"], "lossy", "the file's own format")


class Facts(unittest.TestCase):
    """What a listener is told besides the verdict:
    damage, missing songs, mono, heavy clipping...; never DC offset or dropouts, and no fix for them."""

    def f(self, kind, verdict, summary="", confidence=0.9, fix=None):
        return {"kind": kind, "verdict": verdict, "summary": summary, "confidence": confidence, "fix": fix}

    def test_only_what_a_listener_acts_on(self):
        dc_fix = {"kind": "dc", "label": "Remove the DC offset"}
        tracks = {
            "a/1.flac": {
                "findings": [
                    self.f("dc", "likely", "Likely DC offset", fix=dc_fix),
                    self.f("dropouts", "likely"),
                    self.f("lossy", "likely"),
                    self.f("channels", "likely", "Likely mono: identical"),
                ]
            },
            "a/2.flac": {
                "findings": [
                    self.f("integrity", "likely", "Likely damaged"),
                    self.f("channels", "likely", "Likely mono"),
                    self.f("clipping", "suspect", "Suspect clipping", confidence=0.6),
                ]
            },
            "a/3.flac": {
                "findings": [
                    self.f("clipping", "suspect", "Suspect clipping", confidence=0.95),
                    self.f(
                        "channels",
                        "likely",
                        "Likely one channel inverted",
                        fix={"kind": "polarity", "label": "Flip it"},
                    ),
                ]
            },
        }
        out = decide.listener_facts(tracks, [self.f("gapless", "ok")], missing="Missing track 4")
        kinds = [x["kind"] for x in out["facts"]]
        self.assertEqual(kinds, ["damaged", "missing", "inverted", "clipped", "mono"])
        self.assertNotIn("dc", str(out), "DC offset is never said, nor offered as a fix")
        self.assertEqual(out["tracks"]["a/2.flac"], ["damaged", "mono"], "light clipping isn't said")
        fact = {x["kind"]: x for x in out["facts"]}
        self.assertEqual(fact["damaged"]["songs"], ["a/2.flac"])
        self.assertEqual(fact["inverted"]["fixes"], {"a/3.flac": {"kind": "polarity", "label": "Flip it"}})
        self.assertEqual(fact["missing"]["text"], "Missing track 4")
        self.assertEqual(decide.listener_facts({"a/1.flac": tracks["a/1.flac"]})["facts"][0]["kind"], "mono")
        self.assertEqual(decide.listener_facts({})["facts"], [])

    def test_the_damage_check_s_songs_are_damaged_too(self):
        tracks = {
            "a/1.flac": {"findings": []},
            "a/2.flac": {"findings": [{**self.f("integrity", "likely"), "where": "corrupt audio at 0:12"}]},
        }
        out = decide.listener_facts(tracks, damage={"a/1.flac": "file cut short at 0:36", "a/2.flac": "doesn't decode"})
        fact = out["facts"][0]
        self.assertEqual((fact["kind"], fact["songs"]), ("damaged", ["a/1.flac", "a/2.flac"]))
        self.assertEqual(
            fact["where"],
            {"a/1.flac": "file cut short at 0:36", "a/2.flac": "corrupt audio at 0:12"},
            "the song's own check says where when it can",
        )
        self.assertEqual(out["tracks"], {"a/1.flac": ["damaged"], "a/2.flac": ["damaged"]}, "never twice")

    def test_picks_spread_over_the_album(self):
        self.assertEqual(decide.picks(2), [0, 1])
        self.assertEqual(decide.picks(10), [0, 4, 9])  # round(4.5) is 4: banker's rounding, still the middle


class Sizes(unittest.TestCase):
    def s(self, verdict, tier, **kw):
        q = {"verdict": verdict, "detail": verdict.replace("_", " "), "hires": kw.pop("hires", False)}
        return decide.tier_pick(q, tier, **kw)

    def fmts(self, verdict, **kw):
        return tuple(self.s(verdict, t, **kw)["format"] for t in decide.TIER_ORDER)

    def test_each_verdict_at_each_size(self):
        self.assertEqual(self.fmts("lossy"), ("original",) * 3, "lossy files are never converted again")
        self.assertEqual(
            self.fmts("lossy_source"), ("aac256",) * 3, "a lossless copy of lossy audio keeps nothing more"
        )
        self.assertEqual(self.fmts("padded", hires=True, lossless="alac16"), ("aac256", "alac16", "alac16"))
        self.assertEqual(self.fmts("none"), ("aac256", "flac16", "flac16"))
        self.assertEqual(self.fmts("none", hires=True, hires_as="original"), ("aac256", "flac16", "original"))
        for v in ("none", "unchecked"):
            self.assertEqual(self.fmts(v, hires=True), ("aac256", "flac16", "flac24"), v)

    def test_every_pick_has_a_reason(self):
        for v in ("lossy", "lossy_source", "padded", "none", "unchecked"):
            for t in decide.TIER_ORDER:
                for hires in (False, True):
                    r = self.s(v, t, hires=hires)
                    self.assertTrue(r["reason"] and r["why"], (v, t, hires))


GB = 10**9


class Room(unittest.TestCase):
    def test_what_the_phone_has_room_for(self):
        self.assertEqual(decide.room_for({"free": 100 * GB, "total": 256 * GB}), 98 * GB)  # a tenth, at most 2 GB
        self.assertEqual(decide.room_for({"free": 40 * GB, "total": 0}), 38 * GB)
        self.assertEqual(decide.room_for({"free": 10 * GB, "total": 16 * GB}), 10 * GB - 1.6 * GB)
        self.assertGreater(decide.room_for({"free": 2.7 * GB, "total": 128 * GB}), 6 * 10**6)  # a small album fits
        self.assertIsNone(decide.room_for({}))

    def test_nothing_is_recommended(self):
        for gone in ("recommend", "hires_as", "fit_budget", "summary", "tier_detail"):
            self.assertFalse(hasattr(decide, gone), gone)


class SourceNotes(unittest.TestCase):
    def test_source_notes_for_the_phone(self):
        self.assertEqual(
            decide.source_note({"verdict": "lossy_source", "detail": "d"}),
            {"verdict": "lossy_source", "label": "Made from a compressed file", "detail": "d"},
        )
        self.assertEqual(decide.source_note({"verdict": "none"}), {})


if __name__ == "__main__":
    unittest.main()


class PhoneVerdict(unittest.TestCase):
    def test_only_what_the_check_found(self):
        self.assertEqual(decide.phone_verdict({"verdict": "unchecked"}), {})
        self.assertEqual(decide.phone_verdict({"verdict": "none"}), {})
        for gone in ("lossless", "upsampled", "inconclusive"):
            self.assertEqual(decide.phone_verdict({"verdict": gone, "hires": True}), {}, gone)
        v = decide.phone_verdict({"verdict": "padded", "hires": True, "detail": "Upscaled from 16-bit"})
        self.assertEqual(v, {"verdict": "padded", "hires": True, "detail": "Upscaled from 16-bit"})
        self.assertEqual(decide.phone_verdict({"verdict": "lossy_source", "codec": "aac"})["verdict"], "lossy_source")
        self.assertEqual(decide.phone_verdict({"verdict": "lossy_source"}), {}, "a kept one without its grid")
