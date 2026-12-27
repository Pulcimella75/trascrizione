"""Avvio: python -m unittest discover tests"""

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).parent.parent))

from core.exporter import build_text, save_transcription


def seg(text, start, end):
    return SimpleNamespace(text=text, start=start, end=end)


class ExporterTest(unittest.TestCase):
    SEGMENTS = [seg("Prima.", 0, 2), seg("Seconda.", 2.2, 4), seg("Dopo la pausa.", 3725.5, 3727)]

    def test_paragrafi_sulle_pause(self):
        self.assertEqual(build_text(self.SEGMENTS), "Prima. Seconda.\n\nDopo la pausa.")

    def test_paragrafo_lungo_si_chiude_a_fine_frase(self):
        segments = [seg("a" * 800, 0, 1), seg("fine.", 1, 2), seg("Nuovo.", 2, 3)]
        self.assertEqual(build_text(segments), "a" * 800 + " fine.\n\nNuovo.")

    def test_salvataggio_non_sovrascrive(self):
        with tempfile.TemporaryDirectory() as folder:
            first = save_transcription("uno", folder, "file v1.2")
            second = save_transcription("due", folder, "file v1.2")
            self.assertEqual(Path(first).name, "file v1.2.txt")
            self.assertEqual(Path(second).name, "file v1.2 (2).txt")
            self.assertEqual(Path(first).read_text(encoding="utf-8"), "uno")


if __name__ == "__main__":
    unittest.main()
