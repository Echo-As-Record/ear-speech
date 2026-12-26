"""公开任务协议边界；不安装 SDK、模型或数据库。"""

import asyncio
import hashlib
import os
import tomllib
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile
from typing import Any
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from modules.ambient import main, worker
from modules.ambient.decoder import InvalidAudio
from modules.ambient.pcm import MAX_INPUT, RATE
from tools.pack import FILES, MODULE, ROOT, pack

SETTINGS = {"threshold": 0.5, "minimum_duration_ms": 200, "category_filter": "all"}
INPUT: main.Frame = {
    "type": "audio",
    "format": None,
    "media_type": "audio/wav",
    "file_size_bytes": 10,
    "started_at": "2026-01-01T00:00:00Z",
    "ended_at": "2026-01-01T00:00:02Z",
    "timezone": "UTC",
}
START = {"handle": "test-task", "input": INPUT, "settings": SETTINGS}
REQUEST = {
    "service": "ear.processor",
    "version": "2.0",
    "caller": {"module": "ear.core.main", "instance": "r1"},
    "method": "start",
    "arguments": START,
}


class Peer:
    def __init__(self, scratch: Path) -> None:
        self.resources = {"runtime": str(scratch)}
        self.binding = "binding-1"
        self.changed = asyncio.Event()
        self.calls: list[tuple[str, main.Frame]] = []
        self.bad_ack = ""

    def select(self, service: str, provider: str, version: str) -> str | None:
        if (service, provider, version) == ("ear.task_context", "ear.core.main", "3.0"):
            return self.binding
        return None

    async def call(self, binding: str, method: str, args: main.Frame) -> main.Frame:
        if binding != "binding-1" or args["handle"] != "test-task":
            raise AssertionError("transferred handle")
        self.calls.append((method, args))
        if method == self.bad_ack:
            return {"received": 1}
        if method == "open":
            return {"size": 10}
        return {"received": True}


class ModuleTests(IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.scratch = Path(self.enterContext(TemporaryDirectory(dir="/var/tmp")))
        self.peer = Peer(self.scratch)
        self.module = main.Processor(self.peer)
        self.addAsyncCleanup(self.module.close)
        self.digest = hashlib.sha256(b"0123456789").hexdigest()
        self.receive = self.enterContext(
            patch.object(main, "receive_source", AsyncMock(return_value=self.digest))
        )
        self.decode = self.enterContext(
            patch.object(main, "decode", AsyncMock(return_value=2 * RATE))
        )
        self.model = self.enterContext(
            patch.object(main, "infer", AsyncMock(return_value=[]))
        )

    async def execute(self, args: main.Frame = START) -> list[str]:
        self.assertEqual(
            await self.module.invoke(1, REQUEST | {"arguments": args}),
            {"accepted": True},
        )
        self.assertEqual(self.peer.calls, [])
        assert self.module.job
        await asyncio.wait_for(self.module.job, 3)
        return [method for method, _ in self.peer.calls]

    async def test_description_and_admission(self) -> None:
        describe = REQUEST | {"method": "describe", "arguments": {}}
        self.assertEqual(await self.module.invoke(1, describe), main.DESCRIPTION)
        for invalid in (
            REQUEST | {"caller": {"module": "other", "instance": "r2"}},
            REQUEST | {"version": "1.0"},
            REQUEST | {"service": "ear.app"},
            describe | {"arguments": START},
            REQUEST | {"arguments": {"input": INPUT, "handle": "test-task"}},
            REQUEST
            | {"arguments": START | {"settings": SETTINGS | {"threshold": True}}},
            REQUEST | {"arguments": START | {"input": INPUT | {"path": "file"}}},
            REQUEST | {"arguments": START | {"handle": ""}},
        ):
            with self.assertRaises(ValueError):
                await self.module.invoke(2, invalid)
        self.peer.binding = ""
        with self.assertRaises(ValueError):
            await self.module.invoke(3, REQUEST)
        self.assertIsNone(self.module.job)

    async def test_single_open_ordered_emit_and_receipt(self) -> None:
        self.model.return_value = [{"data": {"score": 0.8}}, {"data": {"score": 0.7}}]
        custom = SETTINGS | {"category_filter": "exclude_speech"}
        self.assertEqual(
            await self.execute(START | {"settings": custom}),
            ["open", "emit", "emit", "complete"],
        )
        self.receive.assert_awaited_once()
        assert self.model.await_args is not None
        self.assertEqual(self.model.await_args.args[3], custom)
        self.assertEqual(
            [args["record"] for _, args in self.peer.calls[1:3]],
            self.model.return_value,
        )
        self.assertEqual(
            self.peer.calls[-1][1],
            {"handle": "test-task", "size": 10, "sha256": self.digest},
        )

    async def test_empty_result_and_unknown_terminal_never_replayed(self) -> None:
        self.peer.bad_ack = "complete"
        self.assertEqual(await self.execute(), ["open", "complete"])

    async def test_next_start_arrives_with_previous_receipt(self) -> None:
        terminal = asyncio.Event()
        original = self.peer.call

        async def call(binding: str, method: str, args: main.Frame) -> main.Frame:
            result = await original(binding, method, args)
            if method == "complete":
                terminal.set()  # 应答已发出，旧的绑定监听任务尚未退出。
            return result

        with patch.object(self.peer, "call", call):
            await self.module.invoke(1, REQUEST)
            await asyncio.wait_for(terminal.wait(), 2)
            self.assertEqual(await self.module.invoke(2, REQUEST), {"accepted": True})
            assert self.module.job
            await asyncio.wait_for(self.module.job, 2)
        self.assertEqual([m for m, _ in self.peer.calls], ["open", "complete"] * 2)

    async def test_no_partial_completion_on_bad_emit_ack(self) -> None:
        self.model.return_value = [{}, {}]
        self.peer.bad_ack = "emit"
        self.assertEqual(await self.execute(), ["open", "emit", "fail"])

    async def test_reject_before_open(self) -> None:
        for change in (
            {"file_size_bytes": MAX_INPUT + 1},
            {"ended_at": None},
            {"file_size_bytes": 0},
            {"media_type": "text/plain"},
        ):
            self.peer.calls.clear()
            self.assertEqual(
                await self.execute(START | {"input": INPUT | change}), ["reject"]
            )
        self.receive.assert_not_awaited()

    async def test_failure_classification_and_redaction(self) -> None:
        for stage, error, outcome in (
            (self.receive, EOFError("private"), "fail"),
            (self.decode, InvalidAudio("private"), "reject"),
            (self.model, RuntimeError("private"), "fail"),
        ):
            self.peer.calls.clear()
            stage.side_effect = error
            self.assertEqual(await self.execute(), ["open", outcome])
            self.assertNotIn("private", repr(self.peer.calls))
            stage.side_effect = None

    async def test_busy_and_lost_binding_or_shutdown(self) -> None:
        entered, cancelled = asyncio.Event(), asyncio.Event()

        async def wait(*_: Any) -> None:
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        self.model.side_effect = wait
        for stopping in (False, True):
            self.peer.calls.clear()
            entered.clear()
            cancelled.clear()
            self.peer.binding = "binding-1"
            await self.module.invoke(1, REQUEST)
            await asyncio.wait_for(entered.wait(), 2)
            with self.assertRaises(RuntimeError):
                await self.module.invoke(2, REQUEST)
            if stopping:
                await self.module.close()
            else:
                self.peer.binding = "binding-2"
                self.peer.changed.set()
                assert self.module.job
                await asyncio.wait_for(self.module.job, 2)
            self.assertTrue(cancelled.is_set())
            self.assertEqual([m for m, _ in self.peer.calls], ["open"])

    def test_manifest_and_no_overwrite(self) -> None:
        doc = tomllib.loads((ROOT / "package.toml").read_text())
        (module,) = doc["modules"]
        self.assertEqual(
            (doc["package"]["namespace"], doc["package"]["id"], module["id"]),
            ("ear", "audio", "ambient"),
        )
        self.assertEqual(module["provides"], {"ear.processor": ["2.0"]})
        self.assertEqual(
            module["requires"],
            [{"service": "ear.task_context", "version": "3.0", "optional": False}],
        )
        self.assertTrue(all((ROOT / MODULE / name).is_file() for name in FILES))
        p = self.scratch
        with self.assertRaises(FileExistsError):
            pack(p, python=p, packages=p, tenon=p, decoder=p, models=p)

    async def test_cancel_reaps_inference_process(self) -> None:
        stub = self.scratch / "stub.py"
        stub.write_text(
            "import os,time\nopen(str(os.getpid())+'.pid','w').close()\ntime.sleep(30)\n"
        )
        with (
            TemporaryFile(dir=self.scratch) as pcm,
            patch.object(worker, "__file__", str(stub)),
        ):
            task = asyncio.create_task(
                worker.infer(
                    pcm,
                    RATE,
                    main.datetime.fromisoformat(INPUT["started_at"]),
                    SETTINGS,
                    self.scratch,
                )
            )
            try:
                async with asyncio.timeout(3):
                    while not (markers := list(self.scratch.glob("*.pid"))):
                        await asyncio.sleep(0.02)
                pid = int(markers[0].stem)
            finally:
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            with self.assertRaises(ProcessLookupError):
                os.kill(pid, 0)
