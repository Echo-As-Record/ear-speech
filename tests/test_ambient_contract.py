"""只验证交接向量的自洽性，不运行环境音模型，也不导入 Core。"""

import json
from datetime import datetime, timedelta
from pathlib import Path
from unittest import TestCase

from tenon_sdk import Frame

ROOT = Path(__file__).parent / "contracts"


def load(name: str) -> Frame:
    return json.loads((ROOT / f"ambient.{name}.json").read_text(encoding="utf-8"))


class HandoffTest(TestCase):
    def test_example_is_a_declared_event(self) -> None:
        spec, vectors = load("description"), load("vectors")
        example = vectors["example_record"]
        (output,) = spec["outputs"]
        self.assertEqual({k: example[k] for k in output}, output)
        (fmt,) = spec["formats"]
        self.assertEqual(fmt["name"], "ear_audio.ambient.v1")
        self.assertEqual(output["format"], fmt["name"])
        data = example["data"]
        self.assertEqual(set(data), set(fmt["definition"]["required"]))
        self.assertEqual(
            set(data), {"label", "class_id", "score", "model_version", "taxonomy"}
        )
        self.assertEqual(vectors["labels"][data["class_id"]], data["label"])
        origin = datetime.fromisoformat(vectors["clock_origin"])
        for key, ms in (("started_at", 29750), ("ended_at", 30000)):
            self.assertEqual(
                datetime.fromisoformat(example[key]),
                origin + timedelta(milliseconds=ms),
            )
        self.assertEqual(data["score"], 0.83)

    def test_window_and_filter_expectations(self) -> None:
        vectors, spec = load("vectors"), load("description")
        options = spec["settings"]["properties"]
        defaults = {k: rule["default"] for k, rule in options.items()}
        self.assertEqual(
            defaults,
            {"threshold": 0.5, "minimum_duration_ms": 200, "category_filter": "all"},
        )
        self.assertEqual(options["category_filter"]["enum"], ["all", "exclude_speech"])
        self.assertEqual((vectors["tick_ms"], vectors["window_ticks"]), (10, 3000))
        cases: list[Frame] = vectors["cases"]
        expected = {case["name"]: case["expected_ms"] for case in cases}
        self.assertEqual(len(cases), len(expected))
        self.assertEqual(expected["short-on-both-sides"], [])
        self.assertEqual(len(expected["only-right"]), 1)
        self.assertEqual(len(expected["both-valid"]), 2)
        self.assertEqual(
            expected["only-drop-speech"],
            [r for r in expected["keep-overlap"] if r[0] != "/m/09x0r"],
        )
        self.assertEqual(expected["last-window"][0][2], 1800000)
        for case in cases:
            with self.subTest(name=case["name"]):
                settings = defaults | case["overrides"]
                self.assertEqual(settings.keys(), defaults.keys())
                for key, start, end, peak in case["expected_ms"]:
                    self.assertIn(key, vectors["labels"])
                    self.assertTrue(0 <= start < end <= case["duration_ms"])
                    self.assertEqual(start // 30000, (end - 1) // 30000)
                    self.assertGreaterEqual(
                        end - start, settings["minimum_duration_ms"]
                    )
                    self.assertTrue(settings["threshold"] <= peak <= 1)
                    if settings["category_filter"] == "exclude_speech":
                        self.assertNotEqual(key, "/m/09x0r")
                    matching = [
                        score
                        for label, lo, hi, score in case["runs"]
                        if label == key and lo * 10 < end and hi * 10 > start
                    ]
                    self.assertEqual(max(matching), peak)
