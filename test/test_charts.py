import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from core.charts import downsample, load_tabs

CONFIG = Path(__file__).resolve().parent / "config" / "dashboard" / "charts"


def tabs_from(files: dict[str, str]) -> list[dict]:
    with tempfile.TemporaryDirectory() as tmp:
        for name, text in files.items():
            (Path(tmp) / name).write_text(text, encoding="utf-8")
        return load_tabs(Path(tmp))


def charts_from(text: str) -> list[dict]:
    return tabs_from({"t.toml": text})[0]["charts"]


class LoadChartsTest(unittest.TestCase):
    def test_test_config(self):
        (tab,) = load_tabs(CONFIG)
        settings = tab["name"], tab["title"], tab["duration"], tab["live"]
        self.assertEqual(settings, ("salon", "Salon", "1 h", True))
        charts = tab["charts"]
        self.assertEqual(charts[0]["title"], "Prise salon")
        power, on = charts[0]["series"]
        self.assertEqual((power["unit"], power["type"]), ("W", "number"))
        self.assertEqual(on["type"], "bool")

    def test_missing_directory(self):
        self.assertEqual(load_tabs(Path("/nulle/part/charts")), [])

    def test_tabs(self):
        """Ordre des noms de fichier, préfixe de tri retiré ; sans réglage : titre = nom, pas de
        durée, pas de direct."""
        tabs = tabs_from({"2-climat.toml": "", "1-automation.toml": 'title = "Auto"'})
        self.assertEqual(
            [(t["name"], t["title"], t["duration"], t["live"], t["charts"]) for t in tabs],
            [("automation", "Auto", "", False, []), ("climat", "climat", "", False, [])],
        )

    def test_defaults(self):
        charts = charts_from('[[charts]]\nseries = [{ path = "/devices/fp2/illuminance/" }]')
        self.assertEqual(
            charts[0]["series"][0],
            {"path": "devices/fp2/illuminance", "label": "illuminance", "unit": "",
             "type": "number", "step": False},
        )

    def test_state(self):
        charts = charts_from(
            '[[charts]]\nseries = [{ path = "p", type = "state", states = ["A", "B"] }]'
        )
        self.assertEqual(charts[0]["series"][0]["states"], ["A", "B"])

    def test_errors(self):
        """Graphique incorrect : ignoré, erreur au journal ; les autres sont gardés."""
        valid = '[[charts]]\ntitle = "ok"\nseries = [{ path = "b" }]\n'
        for text in (
            '[[charts]]\ntitle = "vide"\n',
            '[[charts]]\nseries = [{ label = "sans chemin" }]\n',
            '[[charts]]\nseries = [{ path = "a", type = "texte" }]\n',
            '[[charts]]\nseries = [{ path = "a", type = "state" }]\n',
        ):
            with self.subTest(text=text), self.assertLogs("core.charts", "ERROR"):
                charts = charts_from(text + valid)
                self.assertEqual([c["title"] for c in charts], ["ok"])

    def test_unreadable_file(self):
        with self.assertLogs("core", "ERROR"):
            self.assertEqual(charts_from("[[charts]\n"), [])


class DownsampleTest(unittest.TestCase):
    def test_short_series_unchanged(self):
        points = [[t, t % 7] for t in range(10)]
        self.assertIs(downsample(points, 10), points)

    def test_keeps_peaks_in_order(self):
        points = [[t, 1.0] for t in range(10_000)]
        points[5_000][1] = 99.0
        reduced = downsample(points, 100)
        self.assertLessEqual(len(reduced), 100)
        self.assertIn([5_000, 99.0], reduced)
        self.assertEqual(reduced, sorted(reduced))
        self.assertEqual((reduced[0][0], reduced[-1][0]), (0, 9_999))


if __name__ == "__main__":
    unittest.main()
