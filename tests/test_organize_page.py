"""Organize files is one list, and sorting is a button the user presses."""

import unittest
from pathlib import Path

JS = (Path(__file__).resolve().parent.parent / "libmn" / "gui" / "static" / "js" / "organize.js").read_text(
    encoding="utf-8"
)


class OrganizePage(unittest.TestCase):
    def test_opening_does_not_sort(self):
        self.assertIn('"Sort by tags"', JS)
        self.assertIn("onclick: sortAll", JS, "sorting starts from the button")
        read = JS[JS.index("async function read(") :]
        read = read[: read.index("\n}\n")]
        self.assertNotIn("sortAll(", read, "opening Organize files reads the folder and stops there")

    def test_each_album_has_details_shut_by_default(self):
        self.assertIn('"Details"', JS)
        self.assertRegex(JS, r"details:\s*new Set\(\)", "no album's songs are open at first")

    def test_one_list_with_move_and_put(self):
        for words in (
            "Will move · ",
            "Stays where it is · ",
            "Put in an album…",
            "nothing has moved yet",
            "Move ${plural(",
        ):
            self.assertIn(words, JS)
        for gone in ("Preview before saving", "Where songs go", "Next step:"):
            self.assertNotIn(gone, JS)


if __name__ == "__main__":
    unittest.main()
