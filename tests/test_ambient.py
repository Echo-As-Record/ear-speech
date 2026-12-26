"""用合成的逐类分数检验环境音处理，既不加载权重也不访问 Core。"""

import json
from collections.abc import Generator
from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta
from io import BytesIO
from pathlib import Path
from typing import Any
from unittest import TestCase

from modules.ambient.pcm import MAX_SECONDS, RATE
from modules.ambient.processor import STEP, Model, Settings, process

type Frame = dict[str, Any]
TESTS = Path(__file__).parent
SPEC: Frame = json.loads(
    (TESTS.parent / "modules/ambient/description.json").read_text(encoding="utf-8")
)
VECTORS: Frame = json.loads(
    (TESTS / "ambient.vectors.json").read_text(encoding="utf-8")
)
ORIGIN = datetime.fromisoformat(VECTORS["clock_origin"])
LABELS: dict[str, str] = VECTORS["labels"]
DEFAULTS: Frame = {
    k: rule["default"] for k, rule in SPEC["settings"]["properties"].items()
}
VERSION = "synthetic-protocol-only"
RAIN = "/m/06mb1"


class EventTests(TestCase):
    def test_description_matches_sample_and_defaults(self) -> None:
        sample = VECTORS["example_record"]
        (output,) = SPEC["outputs"]
        (fmt,) = SPEC["formats"]
        self.assertEqual(output, {k: sample[k] for k in output})
        self.assertEqual(fmt["name"], output["format"])
        self.assertEqual(set(sample["data"]), set(fmt["definition"]["required"]))
        self.assertEqual(Settings.parse(DEFAULTS), Settings(0.5, 200, "all"))
        self.assertEqual(
            SPEC["settings"]["properties"]["category_filter"]["enum"],
            ["all", "exclude_speech"],
        )
        self.assertEqual((VECTORS["tick_ms"], VECTORS["window_ticks"]), (10, 3000))
        cases = VECTORS["cases"]
        self.assertTrue(cases)
        self.assertEqual(len({c["name"] for c in cases}), len(cases))

    def test_invalid_frame_counts(self) -> None:
        model = Model(VERSION, LABELS, lambda _: self.fail("unexpected inference"))
        for frames in (RATE - 1, 0, -1, MAX_SECONDS * RATE + 1, True):
            with self.assertRaisesRegex(ValueError, "duration"):
                process(BytesIO(), frames, ORIGIN, DEFAULTS, nullcontext(model))

    def test_all_vectors(self) -> None:
        for case in VECTORS["cases"]:
            with self.subTest(case=case["name"]):
                self.check_vector(case)

    def check_vector(self, case: Frame) -> None:
        # 按实际收到的 PCM 长度展开全局稀疏向量，不用预期事件生成模型回复。
        position = 0

        def score(pcm: bytes) -> dict[str, list[float]]:
            nonlocal position
            count = (len(pcm) + 319) // 320
            result = {key: [0.0] * count for key in LABELS}
            for key, lo, hi, value in case["runs"]:
                for tick in range(max(position, lo), min(position + count, hi)):
                    result[key][tick - position] = value
            position += count
            return result

        frames = case["duration_ms"] * 16
        rows = process(
            BytesIO(bytes(2 * frames)),
            frames,
            ORIGIN,
            DEFAULTS | case["overrides"],
            nullcontext(Model(VERSION, LABELS, score)),
        )
        self.assertEqual(position, (case["duration_ms"] + 9) // 10)
        expected: list[Frame] = []
        sample = VECTORS["example_record"]
        for key, lo, hi, peak in case["expected_ms"]:
            expected.append(
                {
                    **sample,
                    "started_at": ORIGIN + timedelta(milliseconds=lo),
                    "ended_at": ORIGIN + timedelta(milliseconds=hi),
                    "data": {
                        **sample["data"],
                        "class_id": key,
                        "label": LABELS[key],
                        "score": peak,
                    },
                }
            )
        for row in rows:
            for field in ("started_at", "ended_at"):
                self.assertTrue(row[field].endswith("Z"))
                row[field] = datetime.fromisoformat(row[field])
        self.assertCountEqual(rows, expected)

    def test_long_recordings_use_one_session_each(self) -> None:
        for minutes in (5, 15, 30):
            with self.subTest(minutes=minutes):
                self.check_recording(minutes * 2)

    def check_recording(self, windows: int) -> None:
        lifecycle: list[str] = []
        snapshot = DEFAULTS.copy()
        calls = 0

        def score(pcm: bytes) -> dict[str, list[float]]:
            nonlocal calls
            self.assertEqual(len(pcm), 2 * STEP)
            self.assertEqual(pcm[0], calls)
            calls += 1
            snapshot["threshold"] = 1  # 领取后改变外部设置不影响本次任务。
            return {RAIN: [0.6] * 3000}

        @contextmanager
        def session() -> Generator[Model]:
            lifecycle.append("enter")
            try:
                yield Model(VERSION, {RAIN: "Rain"}, score)
            finally:
                lifecycle.append("exit")

        source = BytesIO(bytes(2 * STEP * windows))
        for i in range(windows):
            source.seek(i * 2 * STEP)
            source.write(bytes([i]))
        source.seek(0)
        rows = process(source, STEP * windows, ORIGIN, snapshot, session())
        self.assertEqual((calls, len(rows)), (windows, windows))
        self.assertEqual(lifecycle, ["enter", "exit"])
        for index, row in enumerate(rows):
            self.assertEqual(
                datetime.fromisoformat(row["started_at"]),
                ORIGIN + timedelta(seconds=index * 30),
            )

    def test_only_filter_exact_id_and_keep_distinct_peaks(self) -> None:
        labels = LABELS | {"/synthetic/other": "Speech"}
        scores = [0.9] * 20 + [0.2] + [0.5] * 79
        model = Model(VERSION, labels, lambda _: {k: scores for k in labels})
        rows = process(
            BytesIO(bytes(2 * RATE)),
            RATE,
            ORIGIN,
            DEFAULTS | {"category_filter": "exclude_speech"},
            nullcontext(model),
        )
        self.assertCountEqual(
            [(r["data"]["class_id"], r["data"]["score"]) for r in rows],
            [(k, v) for k in (RAIN, "/synthetic/other") for v in (0.5, 0.9)],
        )

    def test_tail_one_sample_below_minimum(self) -> None:
        for delta in (-1, 0):
            frames = STEP + 3200 + delta
            model = Model(
                VERSION,
                {RAIN: "Rain"},
                lambda b: {RAIN: [1.0] * (3000 if len(b) == STEP * 2 else 20)},
            )
            rows = process(
                BytesIO(bytes(2 * frames)), frames, ORIGIN, DEFAULTS, nullcontext(model)
            )
            self.assertEqual(len(rows), 2 + delta)

    def test_invalid_snapshot(self) -> None:
        for invalid in (
            {},
            DEFAULTS | {"extra": 1},
            DEFAULTS | {"category_filter": "unknown"},
            *(
                DEFAULTS | {"threshold": x}
                for x in (True, -0.1, 1.1, float("nan"), "0.5")
            ),
            *(DEFAULTS | {"minimum_duration_ms": x} for x in (True, 9, 30001, 20.5)),
        ):
            with self.subTest(snapshot=invalid), self.assertRaises(ValueError):
                Settings.parse(invalid)

    def test_invalid_result_or_pcm_never_returns_a_prefix(self) -> None:
        good = {RAIN: [0.8] * 100}
        bad: list[dict[str, list[float]]] = [
            {},
            {"unknown": [0.5] * 100},
            {RAIN: [0.5] * 99},
            {RAIN: [0.5] * 101},
            *(
                {RAIN: [0.5] * 99 + [x]}
                for x in (True, -1.0, 1.01, float("nan"), float("inf"))
            ),
        ]
        for reply in bad:
            with self.assertRaises(ValueError):
                self.run_two_windows(reply)
        for delta in (-1, 1):
            with self.assertRaises(ValueError):
                self.run_two_windows(good, delta)

    def run_two_windows(self, last: dict[str, list[float]], delta: int = 0) -> None:
        replies = iter([{RAIN: [0.7] * 3000}, last])
        model = Model(VERSION, {RAIN: "Rain"}, lambda _: next(replies))
        frames = STEP + RATE
        process(
            BytesIO(bytes(2 * frames + delta)),
            frames,
            ORIGIN,
            DEFAULTS,
            nullcontext(model),
        )

    def test_model_failure_and_exit_failure(self) -> None:
        for stage in ("inference", "exit"):
            with self.subTest(stage=stage):
                self.check_failure(stage)

    def check_failure(self, stage: str) -> None:
        closed = False

        def score(pcm: bytes) -> dict[str, list[float]]:
            if stage == "inference" and len(pcm) < 2 * STEP:
                raise RuntimeError("inference")
            return {RAIN: [0.8] * (len(pcm) // 320)}

        @contextmanager
        def session() -> Generator[Model]:
            nonlocal closed
            try:
                yield Model(VERSION, {RAIN: "Rain"}, score)
            finally:
                closed = True
                if stage == "exit":
                    raise RuntimeError("exit")

        frames = STEP + RATE
        with self.assertRaisesRegex(RuntimeError, stage):
            process(BytesIO(bytes(2 * frames)), frames, ORIGIN, DEFAULTS, session())
        self.assertTrue(closed)

    def test_limit_is_per_recording_not_per_window(self) -> None:
        def detect(events: int, key: str, label: str, version: str) -> list[Frame]:
            # 每 20 ms 中只有前 10 ms 达标，完整窗口内有 1500 条。
            frames = events * 320
            model = Model(
                version,
                {key: label},
                lambda pcm: {key: [0.8, 0.0] * (len(pcm) // 640)},
            )
            return process(
                BytesIO(bytes(2 * frames)),
                frames,
                ORIGIN,
                DEFAULTS | {"minimum_duration_ms": 10},
                nullcontext(model),
            )

        self.assertEqual(len(detect(4096, RAIN, "Rain", VERSION)), 4096)
        with self.assertRaisesRegex(ValueError, "limit"):
            detect(4097, RAIN, "Rain", VERSION)
        # 每条仅三个字符串就占 2048 字节，未达到条数上限先超过 8 MiB。
        wide = "𠀀" * 128
        with self.assertRaisesRegex(ValueError, "limit"):
            detect(4095, wide, wide * 2, wide)
