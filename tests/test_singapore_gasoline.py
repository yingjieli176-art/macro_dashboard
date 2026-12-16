import json
from tempfile import TemporaryDirectory
from pathlib import Path
import unittest

from macro_platform.singapore_gasoline import load_snapshot, update


class SingaporeGasolineTest(unittest.TestCase):
    def test_signed_only_same_day_and_preserve_on_failure(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "prices.json"
            html = json.dumps([
                {"label": "Singapore 92 RON", "data": [{"x": "2025-01-02", "y": 71.1},
                                                       {"x": "2025-01-03", "y": 70}]},
                {"label": "Dated Brent", "data": [{"x": "2025-01-02", "y": 72.2},
                                                   {"x": "2025-01-03", "y": None}]}])
            update(html, path)
            self.assertEqual(load_snapshot(path), [["2025-01-02", -1.1]])
            saved = path.read_bytes()
            for malformed in ("", html.replace("2025-01-02", "2024-01-02"), html.replace("71.1", "0")):
                with self.assertRaises(ValueError):
                    update(malformed, path)
                self.assertEqual(path.read_bytes(), saved)
