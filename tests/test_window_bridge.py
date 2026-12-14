"""The window's pickers (app.Bridge), as the page calls them through pywebview: Choose music folder and Add music's
Choose a folder... (one folder) and Choose files... (several); a cancelled dialog gives nothing."""

import unittest

try:
    import webview
except ImportError:  # the gui extra isn't installed
    webview = None

from libmn.gui.app import Bridge


@unittest.skipIf(webview is None, "pywebview not installed")
class Pickers(unittest.TestCase):
    def setUp(self):
        self.asked = []
        self.answer = None

        class Window:
            def create_file_dialog(w, dialog_type, directory="", allow_multiple=False, **_):
                self.asked.append((dialog_type, directory, allow_multiple))
                return self.answer

        self.bridge = Bridge()
        self.bridge._window = Window()

    def test_a_folder(self):
        self.answer = ("/Users/me/Music",)
        self.assertEqual(self.bridge.choose_folder("/Users/me"), "/Users/me/Music")
        self.assertEqual(self.asked, [(webview.FileDialog.FOLDER, "/Users/me", False)])

    def test_several_files(self):
        self.answer = ("/a/1.flac", "/a/2.mp3")
        self.assertEqual(self.bridge.choose_files(), ["/a/1.flac", "/a/2.mp3"])
        self.assertEqual(self.asked, [(webview.FileDialog.OPEN, "", True)])

    def test_cancelled(self):
        self.assertIsNone(self.bridge.choose_folder())
        self.assertEqual(self.bridge.choose_files(), [])


if __name__ == "__main__":
    unittest.main()
