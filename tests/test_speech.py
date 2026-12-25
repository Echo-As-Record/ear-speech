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
from delivery import inspect_speech
from speech_contract import (
    FIXTURE,
    FORMAT,
    MAX_FRAMES,
    MODEL,
    candidate,
    describe,
    schema,
    validate,
)
from speech_peer import Admit, pin, receive, transcribe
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
    def test_sdk_and_license_required(self) -> None:
        import shutil

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            package = speech_package(root, "fixture")
            for missing in ("TENON-LICENSE", "tenon_sdk.py"):
                partial = root / (missing + "-missing")
                shutil.copytree(
                    package, partial, ignore=shutil.ignore_patterns(missing)
                )
                with (
                    self.subTest(missing=missing),
                    self.assertRaisesRegex(ValueError, "layout"),
                ):
                    inspect_speech(partial)
            sdk = package / "tenon_sdk.py"
            sdk.write_bytes(b"")
            with self.assertRaisesRegex(ValueError, "entry"):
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
        self.assertEqual(manifest["package"]["version"], "0.4.0")
        self.assertEqual(module["version"], "0.4.0")
        self.assertEqual(module["provides"], {"ear.processor": ["1.0"]})
        self.assertEqual(
            module["requires"],
            [{"service": "ear.task_context", "version": "2.0", "optional": False}],
        )
        self.assertNotIn("extensions", module)
        spec = describe()
        self.assertEqual(set(spec), {"inputs", "outputs", "formats"})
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

    def test_frozen_peer_decoder_and_private_names(self) -> None:
        with TemporaryDirectory() as tmp:
            pkg = speech_package(Path(tmp), "fixture")
            checked = inspect_speech(pkg)
            self.assertEqual(checked.name, "测试替身（非识别）")
            self.assertEqual(checked.peer["model"], FIXTURE)
            for filename, value in (
                ("peer.json", checked.peer | {"model": "other"}),
                ("decoder.json", checked.decoder | {"ffmpeg": "bad"}),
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
        self.lose_reply = False
        self.tools = MagicMock(spec=Tools)
        self.tools.pin.return_value = {"ffmpeg": "test"}
        self.worker = tenon_speech.SpeechWorker(
            self.link, self.tools, self.peer, {"ffmpeg": "test"}
        )
        self.addAsyncCleanup(self.worker.cancel_job)
        self.ctx: Frame = {
            "handle": "h",
            "type": "audio",
            "format": None,
            "media_type": "audio/mp4",
            "timezone": None,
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
        if self.lose_reply and method in ("complete", "reject", "fail"):
            raise TimeoutError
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

    async def rejected(self, reason: str) -> None:
        self.calls.clear()
        await self.worker.run("binding", self.ctx)
        method, args = self.calls[-1]
        self.assertEqual(method, "reject")
        self.assertEqual(set(args), {"reason", "message", "handle"})
        self.assertEqual((args["reason"], args["handle"]), (reason, "h"))
        self.assertEqual(args["message"], tenon_speech.REJECTIONS[reason])
        self.assertFalse(
            {"complete", "fail"}.intersection(name for name, _ in self.calls)
        )

    async def test_describe_only_accepts_core_without_task_arguments(self) -> None:
        params: Frame = {
            "service": "ear.processor",
            "version": "1.0",
            "method": "describe",
            "arguments": {},
            "caller": {"module": "ear.core.main", "instance": "i"},
        }
        self.assertEqual(await self.worker.invoke(3, params), describe())
        self.link.select.assert_called_with("ear.task_context", "ear.core.main", "2.0")
        for wrong in (
            {"caller": {"module": "other.core.main", "instance": "i"}},
            {"arguments": {"ticket": "x"}},
            {"service": "demo.speech"},
            {"version": "2.0"},
            {"method": "start"},
        ):
            with self.assertRaises(ServiceError):
                await self.worker.invoke(3, params | wrong)
        self.link.call.assert_not_awaited()
        self.assertIsNone(self.worker.job)

    async def test_start_verify_and_checks_for_decode_recognition_and_each_window(
        self,
    ) -> None:
        params: Frame = {
            "service": "ear.processor",
            "version": "1.0",
            "method": "start",
            "caller": {"module": "ear.core.main", "instance": "core"},
            "arguments": {"ticket": "t"},
        }
        for extra in (
            {"version": "2.0"},
            {"arguments": {"ticket": "t", "model": MODEL}},
        ):
            with self.assertRaises(ServiceError):
                await self.worker.invoke(7, params | extra)
        self.assertEqual(await self.worker.invoke(7, params), {"accepted": True})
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
        self.assertEqual(self.calls[0][1], {"ticket": "t"})
        receipt = {"handle": "h", "size": 1, "sha256": hashlib.sha256(b"x").hexdigest()}
        self.assertEqual(self.calls[2][1], receipt)
        result = self.calls[-1][1]
        self.assertEqual(result, receipt | {"records": result["records"]})
        validate(result["records"], START, FIXTURE, SIZE, [True, True])

    def outcomes(self) -> list[str]:
        return [
            method
            for method, _ in self.calls
            if method in ("complete", "reject", "fail")
        ]

    async def test_lost_reply_never_sends_a_second_outcome(self) -> None:
        self.lose_reply = True
        await self.worker.run("binding", self.ctx)
        self.assertEqual(self.outcomes(), ["complete"])
        with patch.dict(self.ctx, ended_at=None):
            await self.rejected("invalid-input")
        self.assertEqual(self.outcomes(), ["reject"])
        self.decode.side_effect = RuntimeError("decoder launch failed")
        await self.fails("processor-failed")
        self.assertEqual(self.outcomes(), ["fail"])

    async def test_monitor_error_at_completion_cannot_publish_another_outcome(
        self,
    ) -> None:
        computing, checking, stopped = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def finish(*_args: object) -> list[Frame]:
            computing.set()
            await checking.wait()
            return []

        async def overlap(_binding: str, _auth: Frame) -> None:
            if computing.is_set():
                checking.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    stopped.set()
                    raise ServiceError("interrupted") from None

        self.lose_reply = True
        with (
            patch.object(self.worker, "check", side_effect=overlap),
            patch.object(self.worker, "candidates", side_effect=finish),
        ):
            async with asyncio.timeout(5):
                await self.worker.run("binding", self.ctx)
        self.assertTrue(stopped.is_set())
        self.assertEqual(self.outcomes(), ["complete"])

    async def test_only_accepted_new_ticket_replaces_a_pending_receipt(self) -> None:
        pending, closed = asyncio.Event(), asyncio.Event()

        async def route(
            binding: str, method: str, args: Frame, *, parent: int | None = None
        ) -> Frame:
            if method == "accept":
                if args["ticket"] == "bad":
                    raise ServiceError("interrupted")
                return self.ctx | {"handle": "next", "ended_at": None}
            if args["handle"] == "next":
                self.assertTrue(closed.is_set())
                self.calls.append((method, args))
                return {}
            response = await self.call(binding, method, args, parent=parent)
            if method == "complete":
                pending.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    closed.set()
            return response

        self.link.call.side_effect = route
        params: Frame = {
            "service": "ear.processor",
            "version": "1.0",
            "method": "start",
            "caller": {"module": "ear.core.main", "instance": "i"},
        }
        async with asyncio.timeout(5):
            previous = self.worker.job = asyncio.create_task(
                self.worker.run("binding", self.ctx)
            )
            await pending.wait()
            with self.assertRaises(ServiceError):
                await self.worker.invoke(8, params | {"arguments": {"ticket": "bad"}})
            self.assertFalse(previous.done())
            await self.worker.invoke(9, params | {"arguments": {"ticket": "new"}})
            self.assertTrue(previous.cancelled())
            assert self.worker.job
            await self.worker.job
        self.assertEqual(self.outcomes(), ["complete", "reject"])
        self.assertEqual(self.calls[-1][1]["handle"], "next")

    async def test_quiet_boundary_is_zero_records_not_rejection(self) -> None:
        self.frames = RATE
        self.parts = [Segment(0, RATE, bytes(2 * RATE))]
        for media in ("audio/wav", "audio/mp4"):
            for delta in (-1000, 1000):
                self.calls.clear()
                self.ctx.update(
                    media_type=media,
                    ended_at=(
                        START + duration(RATE) + timedelta(microseconds=delta)
                    ).isoformat(),
                )
                await self.worker.run("binding", self.ctx)
                self.assertEqual(self.calls[-1][0], "complete")
                self.assertEqual(self.calls[-1][1]["records"], [])
        self.assertNotIn("window", (self.root / "events").read_text())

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
                {"ended_at": (START + timedelta(seconds=60.001001)).isoformat()},
                "input-too-large",
            ),
            ({"file_size_bytes": 0}, "invalid-input"),
            ({"ended_at": None}, "invalid-input"),
        ]:
            with patch.dict(self.ctx, extra):
                await self.rejected(reason)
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
        for media in ("audio/wav", "audio/mp4"):
            self.ctx.update(media_type=media)
            start, span, limit = tenon_speech.capture_clock(self.ctx)
            self.assertEqual(
                (start, span, limit),
                (START, duration(SIZE), timedelta(milliseconds=1)),
            )
            with patch.dict(
                self.ctx,
                ended_at=(START + span + limit + timedelta(microseconds=1)).isoformat(),
            ):
                await self.rejected("invalid-input")
        for self.frames in (True, 0, SIZE - RATE, MAX_FRAMES + 1):
            await self.rejected("invalid-input")
        self.frames = SIZE
        self.parts.reverse()
        await self.rejected("invalid-input")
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
                _peer: dict[str, str],
                _scratch: Path,
                _parts: list[Segment],
                _start: datetime,
                admit: Admit,
                windows: list[int] = indices,
            ) -> list[Frame]:
                for i in windows:
                    await admit(i, True)
                return []

            with patch.object(tenon_speech, "transcribe", side_effect=forged):
                await self.fails("invalid-result")
            self.assertEqual(
                sum(name == "check" for name, _ in self.calls), 2 + admitted
            )

    async def test_voiced_pcm_cannot_be_hidden_by_empty_results(self) -> None:
        async def pretend_silent(
            _peer: dict[str, str],
            _scratch: Path,
            parts: list[Segment],
            _start: datetime,
            admit: Admit,
        ) -> list[Frame]:
            for index in range(len(parts)):
                await admit(index, False)
            return []

        with patch.object(tenon_speech, "transcribe", side_effect=pretend_silent):
            await self.fails("invalid-result")

    async def test_changed_decoder_fails_without_child_or_rejection(self) -> None:
        self.tools.pin.return_value = {"ffmpeg": "changed"}
        await self.fails("processor-failed")
        self.decode.assert_not_awaited()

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
