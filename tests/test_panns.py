"""不依赖 PyTorch 或真实权重的模型边界回归。"""

import hashlib
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import MagicMock, patch

from modules.ambient import panns
from modules.ambient.processor import STEP, TICK, process
from tools.prepare_panns import prepare


def table() -> bytes:
    rows = [f'{i},/test/{i},"Label, {i}"' for i in range(527)]
    return ("index,mid,display_name\n" + "\n".join(rows)).encode()


class AssetTests(TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(TemporaryDirectory()))
        files = {panns.LABELS: table(), panns.WEIGHTS: b"synthetic checkpoint"}
        pins = {}
        for name, content in files.items():
            (self.root / name).write_bytes(content)
            pins[name] = len(content), hashlib.sha256(content).hexdigest()
        self.enterContext(patch.dict(panns.FILES, pins))

    def test_require_exact_column_order_and_unique_ids(self) -> None:
        data = table()
        self.assertEqual(panns.labels_from_csv(data)["/test/526"], "Label, 526")
        for malformed in (
            data.replace(b"index,", b"name,"),
            data.replace(b"1,/test/1,", b"0,/test/1,"),
            data.replace(b"/test/1,", b"/test/0,"),
            data.rsplit(b"\n", 1)[0],
        ):
            with self.assertRaises(ValueError):
                panns.labels_from_csv(malformed)

    def test_local_staging_checks_both_assets_before_publish(self) -> None:
        output = self.root / "models"
        with patch("urllib.request.urlopen", side_effect=AssertionError):
            prepare(output, self.root)
            with self.assertRaises(FileExistsError):
                prepare(output, self.root)
            (self.root / panns.WEIGHTS).write_bytes(b"short")
            with self.assertRaisesRegex(ValueError, "size"):
                prepare(self.root / "invalid", self.root)
            self.assertFalse((self.root / "invalid").exists())

    def test_tampering_never_reaches_torch(self) -> None:
        with patch.object(panns, "import_module", side_effect=AssertionError):
            for name in panns.FILES:
                path = self.root / name
                original = path.read_bytes()
                path.write_bytes(bytes(len(original)))
                with (
                    self.assertRaisesRegex(ValueError, "digest"),
                    panns.session(self.root),
                ):
                    self.fail("bad asset accepted")
                path.write_bytes(original)
            (self.root / panns.WEIGHTS).unlink()
            with self.assertRaises(FileNotFoundError), panns.session(self.root):
                self.fail("missing weights accepted")

    def test_one_load_per_recording_and_bounded_tail(self) -> None:
        windows: list[int] = []

        def infer(pcm: bytes) -> MagicMock:
            samples = len(pcm) // 2
            windows.append(samples)
            matrix = MagicMock(shape=(samples // TICK + 1, 527))
            ticks = 3000 if samples == STEP else 20

            def crop(cut: slice) -> MagicMock:
                self.assertEqual(cut, slice(ticks))
                return matrix

            matrix.__getitem__.side_effect = crop
            matrix.transpose.return_value.tolist.return_value = [
                [0.0] * ticks
            ] * 526 + [[0.8] * ticks]
            return matrix

        start = datetime(2026, 1, 1, tzinfo=UTC)
        settings = {
            "threshold": 0.5,
            "minimum_duration_ms": 200,
            "category_filter": "all",
        }
        with patch.object(panns, "_load", return_value=infer) as load:
            for tail in (3199, 3200):
                frames = STEP + tail
                rows = process(
                    BytesIO(bytes(2 * frames)),
                    frames,
                    start,
                    settings,
                    panns.session(self.root),
                )
                self.assertEqual(len(rows), 1 + int(tail == 3200))
                self.assertEqual(rows[0]["data"]["class_id"], "/test/526")
            self.assertEqual(load.call_count, 2)
        self.assertEqual(windows, [STEP, 5120, STEP, 5120])

    def test_bad_grid_and_closed_session(self) -> None:
        with patch.object(panns, "_load") as load:
            with panns.session(self.root) as model:
                for body in (b"", b"x", bytes(2 * STEP + 2)):
                    with self.assertRaisesRegex(ValueError, "window"):
                        model.score(body)
                for shape in ((32, 527), (33, 526), (33, 528)):
                    load.return_value.return_value.shape = shape
                    with self.assertRaisesRegex(ValueError, "grid"):
                        model.score(bytes(6400))
            with self.assertRaisesRegex(RuntimeError, "closed"):
                model.score(bytes(6400))
