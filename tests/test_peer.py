"""单任务进程与 MOSS 帧协议；只使用本地替身和合成 PCM。"""

import asyncio
import io
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import MagicMock, patch

import moss_worker
from audio_decoder import Segment
from audio_layout import RATE
from speech_contract import FIXTURE
from speech_peer import pin, transcribe
from tests.fixtures import boots, fixture_peer

START = datetime(2026, 12, 24, tzinfo=UTC)
WINDOW = Segment(0, RATE, b"\x10\x00" * RATE)


async def allow(index: int, active: bool) -> None:
    assert index == 0 and active


class ProtocolTests(TestCase):
    def test_moss_adapter_accepts_at_most_two_windows(self) -> None:
        engine = MagicMock()
        rr = MagicMock()
        rr._generation.return_value.tokens = 3
        rr._speech.return_value = [
            MagicMock(start=0, end=1, speaker="S01", text="测试")
        ]

        def request(index: int) -> bytes:
            return (
                json.dumps({"index": index, "frames": RATE}).encode()
                + b"\n"
                + WINDOW.pcm_s16le
            )

        out = io.BytesIO()
        src = io.BytesIO(request(0) + request(1))
        moss_worker.handle(src, out, engine, rr)
        self.assertEqual(
            [json.loads(line)["index"] for line in out.getvalue().splitlines()], [0, 1]
        )
        self.assertEqual(rr._speech.call_count, 2)
        with self.assertRaises(ValueError):
            moss_worker.handle(
                io.BytesIO(src.getvalue() + request(2)), io.BytesIO(), engine, rr
            )
        with self.assertRaises(EOFError):
            moss_worker.handle(io.BytesIO(request(0)[:-1]), io.BytesIO(), engine, rr)

    def test_moss_refuses_extra_fields_duplicate_or_mismatched_headers(self) -> None:
        for header in (
            b'{"frames":16000,"index":0,"index":1}\n',
            b'{"frames":16000,"index":1}\n',
            b'{"frames":16000,"index":0,"account":1}\n',
            b'{"frames":16000,"index":false}\n',
            b'{"frames":16000,"index":0}\r\n',
        ):
            with self.subTest(header=header), self.assertRaises(ValueError):
                moss_worker.handle(io.BytesIO(header), io.BytesIO(), None, None)


class ProcessTests(IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(TemporaryDirectory(dir="/var/tmp")))
        self.executable = fixture_peer(self.root)
        self.worker = pin(self.executable, FIXTURE)

    async def run_batch(self) -> str:
        result = await transcribe(self.worker, self.root, [WINDOW], START, allow)
        self.assertEqual(len(result), 1)
        pid = boots(self.root)[-1]
        self.assertFalse((Path("/proc") / pid).exists())
        return pid

    async def test_each_attempt_gets_a_new_process_with_empty_environment(self) -> None:
        launch = asyncio.create_subprocess_exec
        with patch("speech_peer.asyncio.create_subprocess_exec", wraps=launch) as spawn:
            a, b = await self.run_batch(), await self.run_batch()
        self.assertNotEqual(a, b)
        self.assertEqual(boots(self.root), [a, b])
        for invocation in spawn.await_args_list:
            self.assertEqual(invocation.args, (str(self.executable),))
            self.assertEqual(invocation.kwargs["env"], {})
            self.assertTrue(invocation.kwargs["close_fds"])
            self.assertEqual(invocation.kwargs["stderr"], asyncio.subprocess.DEVNULL)

    async def test_startup_failure_and_rebuild_only_on_next_batch(self) -> None:
        marker = self.root / "bad-start"
        marker.touch()
        with self.assertRaises(ValueError):
            await self.run_batch()
        (failed,) = boots(self.root)
        self.assertFalse((Path("/proc") / failed).exists())
        self.assertEqual(marker.resolve(), self.root / "bad-start")
        marker.unlink()
        self.assertNotEqual(await self.run_batch(), failed)

    async def test_wrong_model_does_not_receive_pcm(self) -> None:
        (self.root / "wrong-model").touch()
        with self.assertRaisesRegex(ValueError, "invalid handshake"):
            await self.run_batch()
        (pid,) = boots(self.root)
        self.assertFalse((Path("/proc") / pid).exists())
        self.assertNotIn("window", (self.root / "events").read_text())

    async def test_startup_and_exit_timeouts_reap_child(self) -> None:
        for marker, timeout in (
            ("slow-start", "READY_TIMEOUT"),
            ("slow-exit", "CLOSE_TIMEOUT"),
        ):
            flag = self.root / marker
            flag.touch()
            with patch("speech_peer." + timeout, 0.5), self.assertRaises(TimeoutError):
                await self.run_batch()
            self.assertFalse((Path("/proc") / boots(self.root)[-1]).exists())
            self.assertEqual(flag.resolve(), self.root / marker)
            flag.unlink()
        self.assertEqual(len(boots(self.root)), 2)
        self.assertEqual((self.root / "events").read_text().count("window "), 1)

    async def test_timeout_terminates_child_no_implicit_replay(self) -> None:
        (self.root / "pause").touch()
        with patch("speech_peer.WINDOW_TIMEOUT", 0.3), self.assertRaises(TimeoutError):
            await self.run_batch()
        (pid,) = boots(self.root)
        self.assertFalse((Path("/proc") / pid).exists())
        self.assertEqual((self.root / "events").read_text().count("window "), 1)

    async def test_repeated_cancellation_during_launch_still_reaps_child(self) -> None:
        launch = asyncio.create_subprocess_exec
        spawned = asyncio.Event()
        release = asyncio.Event()
        children: list[asyncio.subprocess.Process] = []

        async def delayed(
            *_args: object, **_kwargs: object
        ) -> asyncio.subprocess.Process:
            child = await launch(
                str(self.executable),
                env={},
                cwd=self.root,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
            )
            children.append(child)
            spawned.set()
            await release.wait()
            return child

        with patch("speech_peer.asyncio.create_subprocess_exec", side_effect=delayed):
            task = asyncio.create_task(self.run_batch())
            try:
                await asyncio.wait_for(spawned.wait(), 5)
                task.cancel()
                await asyncio.sleep(0)
                task.cancel()
                release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                self.assertIsNotNone(children[0].returncode)
            finally:
                release.set()
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                for child in children:
                    if child.returncode is None:
                        child.kill()
                        await child.wait()

    async def test_cancellation_reaps_active_child(self) -> None:
        (self.root / "pause").touch()
        task = asyncio.create_task(self.run_batch())
        try:
            async with asyncio.timeout(5):
                while not (self.root / "pid").exists():
                    await asyncio.sleep(0.01)
        finally:
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        (pid,) = boots(self.root)
        self.assertFalse((Path("/proc") / pid).exists())

    async def test_changed_executable_fails_closed(self) -> None:
        pid = await self.run_batch()
        self.executable.write_text(f"#!{sys.executable} -IS\nraise RuntimeError\n")
        with self.assertRaisesRegex(ValueError, "identity changed"):
            await self.run_batch()
        self.assertEqual(boots(self.root), [pid])
