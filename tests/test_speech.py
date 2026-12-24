"""转写模块自己的候选、协议与计算边界；不导入平台代码。"""

import asyncio
import hashlib
import json
import sys
import tomllib
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import MagicMock, patch

from tenon_sdk import Frame, ServiceError, Session

import tenon_speech
from audio_decoder import Segment, Tools
from audio_layout import MAX_INPUT, RATE, STEP, duration, ranges
from delivery import STAMP, inspect_speech
from speech_contract import (
    FIXTURE,
    FORMAT,
    MAX_FRAMES,
    MODEL,
    candidate,
    schema,
    validate,
)
from speech_peer import Admit, SpeechSlot, pin, receive, transcribe
from tests.fixtures import fixture_peer, speech_package

START = datetime(2026, 12, 23, 23, 59, 45, 123456, tzinfo=UTC)
TURN: Frame = {
    "first_frame": 0,
    "after_frame": RATE,
    "speaker": "S01",
    "text": "synthetic",
}
SIZE = 38 * RATE


def row(index: int = 0) -> Frame:
    return candidate(START, MODEL, index, ranges(SIZE)[index], TURN)


class ContractTests(TestCase):
    def test_sdk_and_license_required_even_without_a_stamp(self) -> None:
        import shutil

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            package = speech_package(root, "fixture", resident=False)
            for missing in ("TENON-LICENSE", "tenon_sdk.py"):
                partial = root / (missing + "-missing")
                shutil.copytree(
                    package, partial, ignore=shutil.ignore_patterns(missing, STAMP)
                )
                with (
                    self.subTest(missing=missing),
                    self.assertRaisesRegex(ValueError, "layout"),
                ):
                    inspect_speech(partial, staged=False)
            sdk = package / "tenon_sdk.py"
            sdk.write_bytes(sdk.read_bytes() + b"\n# changed\n")
            with self.assertRaisesRegex(ValueError, "delivery"):
                inspect_speech(package)

    def test_manifest_matches_contract(self) -> None:
        manifest = tomllib.loads(
            (Path(__file__).resolve().parents[1] / "package.toml").read_text()
        )
        (module,) = manifest["modules"]
        self.assertEqual(
            (manifest["package"]["namespace"], manifest["package"]["id"], module["id"]),
            ("demo", "speech", "main"),
        )
        spec = module["extensions"]["ear"]["processor"]
        self.assertEqual(
            spec["outputs"],
            [{"type": "speech", "format": FORMAT, "evidence": "inferred"}],
        )
        self.assertEqual(
            spec["formats"],
            [{"name": FORMAT, "template": "{text}", "definition": schema()}],
        )
        self.assertEqual(
            spec["inputs"],
            [
                {
                    "type": "audio",
                    "media_types": ["audio/mp4", "audio/wav"],
                    "unformatted": True,
                }
            ],
        )
        self.assertEqual(spec["proof_binding"], "package-v1")

    def test_frozen_peer_decoder_and_private_names(self) -> None:
        with TemporaryDirectory() as tmp:
            for resident in (False, True):
                pkg = speech_package(
                    Path(tmp), "resident" if resident else "cold", resident=resident
                )
                title = "测试替身（非识别）" + (" · 同账号短时复用" if resident else "")
                checked = inspect_speech(pkg)
                self.assertEqual(checked.name, title)
                proof, peer, pins = checked.proof, checked.peer, checked.decoder
                self.assertEqual(proof, json.loads((pkg / STAMP).read_bytes())["proof"])
                self.assertEqual(peer["model"], FIXTURE)
                self.assertEqual("mode" in peer, resident)
                for filename, value in (
                    ("peer.json", peer | {"model": "other"}),
                    ("decoder.json", pins | {"ffmpeg": "bad"}),
                ):
                    config = pkg / filename
                    frozen = config.read_bytes()
                    config.write_text(json.dumps(value))
                    with self.assertRaises(ValueError):
                        inspect_speech(pkg)
                    config.write_bytes(frozen)

    def test_window_local_speaker_and_absolute_clock(self) -> None:
        first, second = row(), row(1)
        validate([first, second], START, MODEL, SIZE, [True, True])
        self.assertEqual(second["started_at"], "2026-12-24T00:00:15.123456Z")
        self.assertEqual(second["ended_at"], "2026-12-24T00:00:16.123456Z")
        self.assertEqual(second["data"]["first_frame"], STEP)
        self.assertEqual(second["data"]["speaker"], "S01")
        self.assertEqual(second["data"]["window"], 1)
        self.assertEqual(first["data"]["text"], "synthetic")
        self.assertEqual(first["evidence"], "inferred")

    def test_invalid_times_identity_format_and_untrusted_fields(self) -> None:
        for extra in (
            {"first_frame": -1},
            {"after_frame": RATE + 1},
            {"after_frame": 0},
            {"speaker": "real person"},
            {"text": " "},
            {"text": "abc\0def"},
            {"text": "x" * 16385},
            {"first_frame": False},
            {"user_id": 1},
        ):
            with self.assertRaises(ValueError):
                candidate(START, MODEL, 0, (0, RATE), TURN | extra)
        for error in (
            {"evidence": "observed"},
            {"producer": "demo.speech.main"},
            {"type": "base"},
            {"ended_at": None},
            {"user_id": 2},
            {"data": row()["data"] | {"window": False}},
        ):
            with self.assertRaises(ValueError):
                validate([row() | error, row(1)], START, MODEL, SIZE, [True, True])

    def test_reject_missing_duplicate_reordered_cross_model_and_large_batch(
        self,
    ) -> None:
        for rows in (
            [row()],
            [row(), row(), row(1)],
            [row(1), row()],
            [],
            [row()] * 101,
        ):
            with self.assertRaises(ValueError):
                validate(rows, START, MODEL, SIZE, [True, True])
        with self.assertRaises(ValueError):
            validate([row(), row(1)], START, FIXTURE, SIZE, [True, True])
        with self.assertRaises(ValueError):
            validate([], START, MODEL, MAX_FRAMES + 1, [False, False])
        large = [
            candidate(
                START,
                MODEL,
                0,
                (0, STEP),
                TURN | {"first_frame": n, "text": "z" * 16384},
            )
            for n in range(17)
        ]
        with self.assertRaises(ValueError):
            validate(large, START, MODEL, STEP, [True])
        validate([], START, MODEL, SIZE, [False, False])
        validate([row(1)], START, MODEL, SIZE, [False, True])


class TaskTests(IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(TemporaryDirectory(dir="/var/tmp")))
        self.peer = pin(fixture_peer(self.root), FIXTURE)
        self.link = MagicMock(spec=Session)
        self.link.select.return_value = "binding"
        self.link.resources = {"runtime": str(self.root)}
        self.link.call.side_effect = self.call
        self.calls: list[tuple[str, Frame]] = []
        self.deny = 0
        self.verified: Frame = {"verified": True}
        self.worker = tenon_speech.SpeechWorker(
            self.link, MagicMock(spec=Tools), "f" * 64, self.peer
        )
        self.addAsyncCleanup(self.worker.shutdown)
        self.ctx: Frame = {
            "handle": "h",
            "type": "audio",
            "format": None,
            "media_type": "audio/mp4",
            "device_capture": True,
            "scope": "1" * 64,
            "file_size_bytes": 1,
            "started_at": START.isoformat(),
            "ended_at": (START + duration(SIZE)).isoformat(),
        }
        self.frames = SIZE
        self.parts = [Segment(lo, hi, b"xx" * (hi - lo)) for lo, hi in ranges(SIZE)]
        self.enterContext(patch.object(tenon_speech, "read_window", return_value=b"x"))
        self.decode = self.enterContext(
            patch.object(tenon_speech, "decode_async", side_effect=self.decode_audio)
        )

    async def decode_audio(
        self,
        _tools: Tools,
        _source: object,
        _media: str,
        _size: int,
        _scratch: Path,
        collect: Callable[[Segment], None],
        _clock: object,
    ) -> int:
        for part in self.parts:
            collect(part)
        return self.frames

    async def call(
        self, binding: str, method: str, args: Frame, *, parent: int | None = None
    ) -> Frame:
        self.assertEqual(binding, "binding")
        self.calls.append((method, args))
        if method == "accept":
            self.assertEqual(parent, 7)
            return self.ctx
        self.assertEqual(args["handle"], "h")
        if method == "verify":
            return self.verified
        if method == "check":
            self.assertEqual(args, {"handle": "h"})
            if (
                self.deny
                and sum(name == "check" for name, _ in self.calls) == self.deny
            ):
                raise ServiceError("interrupted")
        return {}

    async def fails(self, reason: str) -> None:
        self.calls.clear()
        await self.worker.run("binding", self.ctx)
        self.assertEqual(self.calls[-1], ("fail", {"handle": "h", "reason": reason}))
        self.assertNotIn("complete", [name for name, _ in self.calls])

    async def test_start_verify_and_checks_for_decode_recognition_and_each_window(
        self,
    ) -> None:
        params: Frame = {
            "service": "demo.speech",
            "version": "2.0",
            "method": "start",
            "caller": {"module": "ear.core.main", "instance": "core"},
            "arguments": {"ticket": "t"},
        }
        for extra in (
            {"version": "1.0"},
            {"arguments": {"ticket": "t", "model": MODEL}},
        ):
            with self.assertRaises(ServiceError):
                await self.worker.start(7, params | extra)
        self.assertEqual(await self.worker.start(7, params), {"accepted": True})
        assert self.worker.job
        await self.worker.job
        self.assertEqual(
            [name for name, _ in self.calls],
            [
                "accept",
                "next",
                "verify",
                "check",
                "check",
                "check",
                "check",
                "complete",
            ],
        )
        self.assertEqual(self.calls[0][1], {"ticket": "t", "proof": "f" * 64})
        receipt = {"handle": "h", "size": 1, "sha256": hashlib.sha256(b"x").hexdigest()}
        self.assertEqual(self.calls[2][1], receipt)
        result = self.calls[-1][1]
        self.assertEqual(result, receipt | {"records": result["records"]})
        validate(result["records"], START, FIXTURE, SIZE, [True, True])

    async def test_recognition_and_each_window_need_current_grant(self) -> None:
        for self.deny in range(1, 5):
            await self.fails("interrupted")
            if self.deny == 1:
                self.decode.assert_not_awaited()
            if self.deny <= 2:
                self.assertFalse((self.root / "events").exists())
            else:
                self.assertEqual(
                    (self.root / "events").read_text().count("window "), self.deny - 3
                )

    async def test_digest_and_input_limits_precede_decode(self) -> None:
        for extra, reason in [
            ({"file_size_bytes": MAX_INPUT + 1}, "input-too-large"),
            (
                {"ended_at": (START + timedelta(seconds=60.201)).isoformat()},
                "input-too-large",
            ),
            ({"file_size_bytes": 0}, "invalid-input"),
            ({"ended_at": None}, "invalid-input"),
        ]:
            with patch.dict(self.ctx, extra):
                await self.fails(reason)
                self.assertEqual(len(self.calls), 1)
        for self.verified in (
            {},
            {"verified": 1},
            {"verified": False},
            {"verified": True, "extra": 1},
        ):
            await self.fails("invalid-result")
        self.decode.assert_not_awaited()

    async def test_decode_clock_and_frame_count_checked_again_before_recognition(
        self,
    ) -> None:
        for media, device, tolerance in (
            ("audio/wav", True, 1),
            ("audio/mp4", False, 1),
            ("audio/mp4", True, 200),
        ):
            self.ctx.update(media_type=media, device_capture=device)
            start, span, limit = tenon_speech.capture_clock(self.ctx)
            self.assertEqual(
                (start, span, limit),
                (START, duration(SIZE), timedelta(milliseconds=tolerance)),
            )
            with patch.dict(
                self.ctx,
                ended_at=(START + span + limit + timedelta(microseconds=1)).isoformat(),
            ):
                await self.fails("invalid-input")
        for self.frames in (True, 0, SIZE - RATE, MAX_FRAMES + 1):
            await self.fails("invalid-input")
        self.frames = SIZE
        self.parts.reverse()
        await self.fails("invalid-input")
        self.assertFalse((self.root / "events").exists())

    async def test_invalid_first_window_stops_before_second_pcm_delivery(self) -> None:
        async def duplicate_turn(reader: asyncio.StreamReader) -> Frame:
            response = await receive(reader)
            if "segments" in response:
                response["segments"] *= 2
            return response

        with patch("speech_peer.receive", side_effect=duplicate_turn):
            await self.fails("processor-failed")
        self.assertEqual((self.root / "events").read_text().count("window "), 1)

    async def test_missing_repeated_or_forged_window_cannot_complete(self) -> None:
        for indices, admitted in (
            ([1, 0], 0),
            ([0, 0], 1),
            ([0], 1),
            ([0, 1], 2),
            ([0, 1, 2], 2),
        ):

            async def forged(
                _parts: list[Segment],
                _start: datetime,
                admit: Admit,
                _scope: str | None,
                windows: list[int] = indices,
            ) -> list[Frame]:
                for i in windows:
                    await admit(i, True)
                return []

            with patch.object(SpeechSlot, "run", side_effect=forged):
                await self.fails("invalid-result")
            self.assertEqual(
                sum(name == "check" for name, _ in self.calls), 2 + admitted
            )

    async def test_voiced_pcm_cannot_be_hidden_by_empty_results(self) -> None:
        async def pretend_silent(
            parts: list[Segment], _start: datetime, admit: Admit, _scope: str | None
        ) -> list[Frame]:
            for index in range(len(parts)):
                await admit(index, False)
            return []

        with patch.object(SpeechSlot, "run", side_effect=pretend_silent):
            await self.fails("invalid-result")

    async def test_stalled_decoder_is_cancelled(self) -> None:
        async def stall(*args: object) -> None:
            await asyncio.Event().wait()

        self.decode.side_effect = stall
        with patch.object(tenon_speech, "STALLED", 0.05):
            await self.fails("interrupted")
        self.decode.assert_awaited_once()
        self.assertFalse((self.root / "events").exists())


class PermissionTests(IsolatedAsyncioTestCase):
    async def test_duplicate_keys_and_extra_output_denied(self) -> None:
        for line in (b'{"index":1,"index":2}\n', b"{}", b"{}\r\n", b'"text"\n'):
            reader = asyncio.StreamReader()
            reader.feed_data(line)
            reader.feed_eof()
            with self.assertRaises((TypeError, ValueError)):
                await receive(reader)

    async def test_child_exit_and_shape_checked_even_after_response(self) -> None:
        with TemporaryDirectory(dir="/var/tmp") as tmp:
            root = Path(tmp)
            peer = root / "worker"
            chunk = Segment(0, RATE, b"xx" * RATE)

            async def admit(index: int, active: bool) -> None:
                self.assertTrue(active)

            for status, exit_code, extra in [
                ("partial", 0, ""),
                ("complete", 3, ""),
                ("complete", 0, "print(42)"),
            ]:
                peer.write_text(f"""#!{sys.executable} -IS
import sys,json
print(json.dumps(dict(ready=True,model={FIXTURE!r})),flush=True)
sys.stdin.buffer.readline();sys.stdin.buffer.read(32000)
print(json.dumps(dict(index=0,status={status!r},segments=[{TURN!r}])),flush=True)
{extra}
sys.exit({exit_code})
""")
                peer.chmod(0o700)
                with self.assertRaises(ValueError):
                    await transcribe(pin(peer, FIXTURE), root, [chunk], START, admit)

    async def test_changed_worker_is_not_launched(self) -> None:
        with TemporaryDirectory(dir="/var/tmp") as tmp:
            root = Path(tmp)
            peer = fixture_peer(root)
            stamp = pin(peer, FIXTURE)
            peer.write_text("#!/bin/sh\nexit 1\n")

            async def deny(index: int, active: bool) -> None:
                self.fail("must not issue")

            with self.assertRaisesRegex(ValueError, "identity changed"):
                await transcribe(
                    stamp, root, [Segment(0, RATE, bytes(RATE * 2))], START, deny
                )
