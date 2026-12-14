"""What ships must carry no GPL code, so flacmn desktop stays under the Apache License 2.0.

LGPL libraries are allowed as separate, replaceable parts (zeroconf; ffmpeg and LAME as programs). mutagen (GPL) is a
dev dependency only, used by tests to cross-check libmn.tagfile; nothing in libmn may import it.
"""

import importlib.metadata as md
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SHIPPED = [("libmn", ("gui",))]  # what PyInstaller bundles, with the GUI's extra
LGPL_ALLOWED = {"zeroconf"}
TEST_ONLY = {"mutagen"}


def _name(requirement: str) -> str:
    return re.match(r"\s*([A-Za-z0-9_.\-]+)", requirement).group(1).lower().replace("_", "-")


def _requires(dist: md.Distribution, extras: tuple) -> list:
    out = []
    for r in dist.requires or []:
        marker = r.split(";", 1)[1] if ";" in r else ""
        if "extra ==" in marker and not any(re.search(rf"extra == ['\"]{e}['\"]", marker) for e in extras):
            continue
        out.append(_name(r))
    return out


def _licence_text(dist: md.Distribution) -> str:
    m = dist.metadata
    parts = [m.get("License-Expression") or "", (m.get("License") or "")[:200]]
    parts += [c for c in (m.get_all("Classifier") or []) if c.startswith("License")]
    return " | ".join(parts)


def shipped_distributions() -> dict:
    """{name: licence text} for everything the shipped packages pull in (installed ones only)."""
    seen, todo = {}, list(SHIPPED)
    while todo:
        name, extras = todo.pop()
        key = name.lower().replace("_", "-")
        if key in seen:
            continue
        try:
            dist = md.distribution(name)
        except md.PackageNotFoundError:
            continue
        seen[key] = _licence_text(dist)
        todo += [(r, ()) for r in _requires(dist, extras)]
    return seen


def is_strong_copyleft(text: str) -> bool:
    plain = re.sub(r"LGPL|Lesser General Public|Library General Public", "", text, flags=re.I)
    return bool(re.search(r"\bA?GPL|General Public License|SSPL", plain, flags=re.I))


class ShippedLicencesTest(unittest.TestCase):
    def test_no_gpl_dependency(self):
        found = shipped_distributions()
        self.assertIn("libmn", found, "install libmn first (pip install -e '.[gui,dev]')")
        bad = {
            n: t
            for n, t in found.items()
            if n != "libmn" and n not in LGPL_ALLOWED and (n in TEST_ONLY or is_strong_copyleft(t))
        }
        self.assertEqual(bad, {}, "a GPL (or similar) package is now shipped with flacmn desktop")

    def test_nothing_imports_mutagen(self):
        pattern = re.compile(r"^\s*(import|from)\s+mutagen\b", re.M)
        hits = [
            str(p.relative_to(ROOT))
            for p in (ROOT / "libmn").rglob("*.py")
            if pattern.search(p.read_text(encoding="utf-8"))
        ]
        self.assertEqual(hits, [])

    def test_classifier(self):
        self.assertTrue(is_strong_copyleft("GPL-2.0-or-later"))
        self.assertTrue(is_strong_copyleft("License :: OSI Approved :: GNU General Public License v3 (GPLv3)"))
        self.assertFalse(is_strong_copyleft("LGPL-2.1-or-later"))
        self.assertFalse(is_strong_copyleft("License :: OSI Approved :: GNU Lesser General Public License v2 (LGPLv2)"))
        self.assertFalse(is_strong_copyleft("MIT | BSD-3-Clause"))


if __name__ == "__main__":
    unittest.main()
