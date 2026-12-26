"""ear.processor 2.0 入口。Tenon 管理连接；每次只处理一份已获授权的录音。"""

import asyncio
import json
import sys
import tomllib
from datetime import UTC, datetime
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryFile
from typing import Any, cast

MODULE = Path(__file__).resolve().parent
ROOT = MODULE.parents[1]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))

from modules.ambient.decoder import InvalidAudio, decode
from modules.ambient.pcm import MAX_INPUT
from modules.ambient.processor import Settings
from modules.ambient.source import STALLED, receive_source
from modules.ambient.worker import infer

type Frame = dict[str, Any]
CORE = "ear.core.main"
DESCRIPTION: Frame = json.loads((MODULE / "description.json").read_bytes())
INPUT = {
    "type",
    "format",
    "media_type",
    "started_at",
    "ended_at",
    "timezone",
    "file_size_bytes",
}


class Interrupted(Exception):
    """绑定失效，旧任务不可转交。"""


def _object(value: object) -> Frame:
    if not isinstance(value, dict):
        raise TypeError("expected an object")
    return cast(Frame, value)


def _time(value: object) -> datetime:
    if not isinstance(value, str):
        raise InvalidAudio
    try:
        instant = datetime.fromisoformat(value)
        if instant.utcoffset() is None:
            raise InvalidAudio
        return instant.astimezone(UTC)
    except ValueError, OverflowError:
        raise InvalidAudio from None


class Processor:
    def __init__(self, link: Any):
        self.link = link
        self.job: asyncio.Task[None] | None = None
        self.finishing = False

    def binding(self) -> str | None:
        return self.link.select("ear.task_context", CORE, "3.0")

    async def invoke(self, _: int, params: Frame) -> Frame:
        args = _object(params.get("arguments"))
        caller = _object(params.get("caller"))
        binding = self.binding()
        if (
            not binding
            or params.get("service") != "ear.processor"
            or params.get("version") != "2.0"
            or caller.get("module") != CORE
            or not isinstance(caller.get("instance"), str)
            or not caller["instance"].strip()
        ):
            raise ValueError("invalid caller or binding")
        if params.get("method") == "describe" and not args:
            return DESCRIPTION
        if (
            params.get("method") != "start"
            or set(args) != {"handle", "input", "settings"}
            or not isinstance(args["handle"], str)
            or not args["handle"].strip()
            or set(_object(args["input"])) != INPUT
            or type(args["input"]["file_size_bytes"]) is not int
            or args["input"]["file_size_bytes"] < 0
        ):
            raise ValueError("invalid start")
        Settings.parse(_object(args["settings"]))
        previous = self.job
        if previous and not previous.done():
            if not self.finishing:
                raise RuntimeError("busy")
            # Core 的终态应答和下一条 start 可以在同一次读管道中到达。
            # 等上次任务回收监听器，不取消它，也不接受并发抢占或换绑。
            await asyncio.shield(previous)
            if self.job is not previous or binding != self.binding():
                raise RuntimeError("busy")
        self.finishing = False
        # SDK 在 handler 返回时写出接手应答；后台任务不继承父调用编号。
        self.job = asyncio.create_task(self._run(binding, args))
        return {"accepted": True}

    async def close(self) -> None:
        if self.job and not self.job.done():
            self.job.cancel()
            await asyncio.gather(self.job, return_exceptions=True)

    async def _run(self, binding: str, args: Frame) -> None:
        async def watch() -> None:
            while True:
                self.link.changed.clear()
                if binding != self.binding():
                    return
                await self.link.changed.wait()

        work = asyncio.create_task(self._attempt(binding, args))
        lost = asyncio.create_task(watch())
        try:
            await asyncio.wait((work, lost), return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in (work, lost):
                if not task.done():
                    task.cancel()
            await asyncio.gather(work, lost, return_exceptions=True)

    async def _attempt(self, binding: str, args: Frame) -> None:
        auth = {"handle": args["handle"]}

        async def call(method: str, payload: Frame) -> Frame:
            if binding != self.binding():
                raise Interrupted
            if method in ("complete", "reject", "fail"):
                self.finishing = True
            result = await self.link.call(binding, method, auth | payload)
            if binding != self.binding():
                raise Interrupted
            result = _object(result)
            if method != "open" and (
                set(result) != {"received"} or result["received"] is not True
            ):
                raise ValueError("invalid receipt")
            return result

        async def run() -> Frame:
            source = args["input"]
            size = source["file_size_bytes"]
            if (
                not size
                or source["type"] != "audio"
                or source["format"] is not None
                or source["media_type"] not in ("audio/wav", "audio/mp4")
            ):
                raise InvalidAudio
            start = _time(source["started_at"])
            end = _time(source["ended_at"])
            if end <= start:
                raise InvalidAudio
            scratch = Path(self.link.resources["runtime"])
            with TemporaryFile(dir=scratch) as raw, TemporaryFile(dir=scratch) as pcm:
                channel = await call("open", {})
                async with asyncio.timeout(STALLED) as deadline:
                    digest = await receive_source(channel, size, raw, deadline)
                frames = await decode(raw, source["media_type"], size, pcm, end - start)
                records = await infer(pcm, frames, start, args["settings"], scratch)
            for record in records:
                await call("emit", {"record": record})
            return {"size": size, "sha256": digest}

        # 终态只发一次，放在异常处理之外，回执丢失时不能再补发另一种终态。
        if args["input"]["file_size_bytes"] > MAX_INPUT:
            await call(
                "reject",
                {"reason": "input-too-large", "message": "录音超过 128 MiB 上限。"},
            )
            return
        try:
            async with asyncio.timeout(1800):
                receipt = await run()
        except Interrupted:
            return
        except InvalidAudio:
            await call(
                "reject",
                {
                    "reason": "invalid-input",
                    "message": "录音格式、内容或时长不符合要求。",
                },
            )
        except Exception:  # noqa: BLE001 -- 包括 SDK 调用异常，不把内部错误转交给 Core。
            await call("fail", {"reason": "processor-failed"})
        else:
            await call("complete", receipt)


async def main() -> None:
    sdk = import_module("tenon_sdk")
    link = await sdk.Session.stdio(busy_type="overloaded")
    processor = Processor(link)
    manifest = tomllib.loads((ROOT / "package.toml").read_text(encoding="utf-8"))
    package = manifest["package"]
    (module,) = (m for m in manifest["modules"] if m["id"] == MODULE.name)
    identity = f"{package['namespace']}.{package['id']}.{module['id']}"

    async def initialize(config: Frame) -> None:
        if (
            config
            or not processor.binding()
            or not Path(link.resources["runtime"]).is_dir()
        ):
            raise ValueError("invalid deployment")

    async def invoke(key: int, params: Frame) -> Frame:
        try:
            return await processor.invoke(key, params)
        except TypeError, ValueError:
            raise sdk.ServiceError("invalid-request") from None
        except RuntimeError:
            raise sdk.ServiceError("overloaded") from None

    await link.run(
        identity, module["version"], initialize, invoke, close=processor.close
    )


if __name__ == "__main__":
    asyncio.run(main())
