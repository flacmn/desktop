"""Codec traces (codec_traces.py) and the rule they feed (decide.track_verdict): a lossy source is called only on a
codec's frame grid; a cliff or dropouts alone make no call."""

import subprocess
import tempfile
import unittest
from pathlib import Path

import numpy as np

from libmn import binaries, codec_traces, decide

FFMPEG = binaries.ffmpeg()


def music_like(rate=44100, seconds=10.0, seed=1):
    """Noise shaped like music (falling treble, changing level), up to 20 kHz."""
    rng = np.random.default_rng(seed)
    n = int(rate * seconds)
    spec = np.fft.rfft(rng.standard_normal(n))
    f = np.fft.rfftfreq(n, 1 / rate)
    spec *= 1 / (1 + f / 2000) ** 0.8
    spec[f > 20000] = 0
    x = np.fft.irfft(spec, n)
    env = 0.6 + 0.4 * np.sin(np.arange(n) / rate * 2 * np.pi * 0.7)
    x = x * env
    return (0.25 * x / np.max(np.abs(x))).astype(np.float32)


def through(x, rate, codec_args, ext):
    """x encoded with ffmpeg and decoded back (mono float)."""
    with tempfile.TemporaryDirectory() as d:
        raw, enc = Path(d) / "in.f32", Path(d) / f"enc.{ext}"
        raw.write_bytes(x.tobytes())
        subprocess.run(
            [
                FFMPEG,
                "-nostdin",
                "-v",
                "error",
                "-f",
                "f32le",
                "-ar",
                str(rate),
                "-ac",
                "1",
                "-i",
                str(raw),
                *codec_args,
                str(enc),
            ],
            check=True,
            **binaries.NO_WINDOW,
        )
        out = subprocess.run(
            [FFMPEG, "-nostdin", "-v", "error", "-i", str(enc), "-f", "f32le", "-ac", "1", "pipe:1"],
            capture_output=True,
            check=True,
            **binaries.NO_WINDOW,
        ).stdout
    return np.frombuffer(out, dtype="<f4")


@unittest.skipUnless(FFMPEG, "ffmpeg required")
class FrameGrid(unittest.TestCase):
    def test_aac_and_vorbis_leave_their_grid_and_the_source_none(self):
        x = music_like()
        self.assertLess(codec_traces.grid(x[44100:], 44100)["contrast"], 2.0)
        for args, ext, codec in (
            (["-c:a", "aac", "-b:a", "256k"], "m4a", "aac"),
            (["-c:a", "libvorbis", "-q:a", "6"], "ogg", "vorbis"),
        ):
            try:
                y = through(x, 44100, args, ext)
            except subprocess.CalledProcessError:
                self.skipTest(f"this ffmpeg has no {args[1]} encoder")
            g = codec_traces.grid(y[44100:], 44100)
            self.assertEqual(g["codec"], codec, g)
            self.assertGreaterEqual(g["contrast"], decide.GRID_FIRM, g)

    def test_too_short_to_judge(self):
        self.assertIsNone(codec_traces.grid(np.zeros(4096, dtype=np.float32), 44100))


class Dropouts(unittest.TestCase):
    def test_a_band_switched_off_in_some_frames_is_found_and_a_filter_is_not(self):
        rate, n = 44100, 1152
        x = music_like(seconds=12.0)
        hop = n // 2
        # an encoder's choice: the band just under 18 kHz switched off in every fifth frame
        frames = []
        for i, s in enumerate(range(0, len(x) - n, hop)):
            spec = np.fft.rfft(x[s : s + n])
            f = np.fft.rfftfreq(n, 1 / rate)
            spec[f > 18000] = 0
            if i % 10 < 3:  # three frames running, so whole analysis frames fall inside
                spec[(f > 16000) & (f <= 18000)] = 0
            frames.append((s, np.fft.irfft(spec, n) * np.hanning(n)))
        y = np.zeros(len(x))
        for s, fr in frames:
            y[s : s + n] += fr
        coded = codec_traces.dropouts(np.stack([y, y], axis=1), rate, 18000)
        self.assertGreaterEqual(coded, 0.08)
        spec = np.fft.rfft(x)
        spec[np.fft.rfftfreq(len(x), 1 / rate) > 18000] = 0
        filtered = np.fft.irfft(spec, len(x))
        self.assertLess(codec_traces.dropouts(np.stack([filtered, filtered], axis=1), rate, 18000), 0.03)

    def test_no_edge_to_judge(self):
        self.assertIsNone(codec_traces.dropouts(np.zeros((44100, 2)), 44100, 8000))


def analysis(windows, rate=44100, verdict="PASS", top=20500, grid=(), drop=None):
    steps = [c for f, c, s in windows if s >= 15]
    return {
        "verdict": verdict,
        "sample_rate": rate,
        "nyquist_hz": rate / 2,
        "top_hz": top,
        "dropouts": drop,
        "cutoff_hz": steps[0] if steps else None,
        "grid": [{"codec": c, "contrast": v, "offset": 0} for c, v in grid],
        "windows": [{"flag": f, "cutoff_hz": c, "step_db": s} for f, c, s in windows],
    }


CLEAN = [("clean", 21000, 6.0)] * 3
CLIFF = [("lossy", 16400, 60.0)] * 3  # MP3 128's place, or an FM broadcast's or a master's filter


class FirmAndLean(unittest.TestCase):
    def test_a_frame_grid_names_the_codec(self):
        c = decide.track_verdict(analysis(CLEAN, grid=[("aac", 23.0), ("aac", 1.0)]))
        self.assertEqual((c["verdict"], c["codec"], c["by"]), ("lossy_source", "aac", "grid"))
        self.assertEqual(decide.note(c), "Made from an AAC file")
        two = decide.track_verdict(analysis(CLEAN, grid=[("vorbis", 3.0), ("vorbis", 2.6)]))
        self.assertEqual(two["codec"], "vorbis")
        self.assertEqual(
            decide.track_verdict(analysis(CLEAN, grid=[("aac", 3.0), ("vorbis", 3.0)]))["verdict"],
            "unknown",
            "two weak peaks that disagree on the codec decide nothing",
        )

    def test_dropouts_make_no_call(self):
        c = decide.track_verdict(analysis(CLIFF, verdict="LIKELY_LOSSY", drop=0.2))
        self.assertEqual(c["verdict"], "unknown")

    def test_a_cliff_alone_makes_no_call(self):
        c = decide.track_verdict(analysis(CLIFF, verdict="LIKELY_LOSSY", drop=0.01))
        self.assertEqual(c["verdict"], "unknown")
        self.assertEqual(decide.note(c), "")

    def test_little_treble_and_an_upscale_make_no_call(self):
        self.assertEqual(decide.track_verdict(analysis(CLEAN, top=13900))["verdict"], "unknown")
        ws = [("clean", 21176, 23.1)] * 3
        self.assertEqual(decide.track_verdict(analysis(ws, rate=96000, verdict="UPSAMPLED"))["verdict"], "unknown")

    def test_a_check_made_before_the_traces_makes_no_call(self):
        old = analysis(CLIFF, verdict="LIKELY_LOSSY")
        del old["grid"]
        self.assertEqual(decide.track_verdict(old)["verdict"], "unknown")


class Album(unittest.TestCase):
    def test_songs_with_a_cliff_alone_are_not_called(self):
        cliff = analysis(CLIFF, verdict="LIKELY_LOSSY", drop=0.0)
        q = decide.album_quality(False, False, [cliff, cliff, analysis(CLEAN)])
        self.assertEqual((q["verdict"], q["detail"]), ("none", ""))

    def test_one_firm_song_decides_the_album(self):
        q = decide.album_quality(False, False, [analysis(CLEAN), analysis(CLEAN, grid=[("aac", 9.0)])])
        self.assertEqual((q["verdict"], q["codec"]), ("lossy_source", "aac"))


if __name__ == "__main__":
    unittest.main()
