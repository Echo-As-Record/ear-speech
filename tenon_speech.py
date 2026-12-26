"""独立授权的短录音转写；复用解码函数，不消费可编辑的布局记录。"""

import asyncio
import hashlib
import re
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryFile
from typing import IO, cast

from tenon_sdk import Frame, RpcError, ServiceError, Session

if __package__:
    from .audio_decoder import InvalidAudio, Segment, Tools, decode_async
    from .audio_layout import MAX_INPUT, RATE, duration, ranges
    from .delivery import inspect_speech
    from .speech_contract import MAX_FRAMES, describe, validate
    from .speech_peer import pin, transcribe
else:  # Tenon 独立交付包保留原有扁平布局。
    from audio_decoder import InvalidAudio, Segment, Tools, decode_async
    from audio_layout import MAX_INPUT, RATE, duration, ranges
    from delivery import inspect_speech
    from speech_contract import MAX_FRAMES, describe, validate
    from speech_peer import pin, transcribe


STALLED = 45.0
MODEL_STALLED = 75.0
TOLERANCE = timedelta(milliseconds=1)
REJECTIONS = {
    "input-too-large": "仅支持不超过 60 秒且不超过 128 MiB 的短录音。",
    "invalid-input": "录音格式、时长或采集时间不符合短录音转写要求。",
}


def context_binding(link: Session) -> str | None:
    return link.select("ear.task_context", "ear.core.main", "3.0")


class InputTooLarge(InvalidAudio):
    pass


class InvalidResult(ValueError):
    pass


def capture_clock(ctx: Frame) -> tuple[datetime, timedelta, timedelta]:
    size = ctx["file_size_bytes"]
    if (
        type(size) is not int
        or size <= 0
        or ctx["type"] != "audio"
        or ctx["format"] is not None
        or ctx["media_type"] not in ("audio/mp4", "audio/wav")
        or ctx["ended_at"] is None
    ):
        raise InvalidAudio
    try:
        start = datetime.fromisoformat(ctx["started_at"])
        end = datetime.fromisoformat(ctx["ended_at"])
    except TypeError, ValueError:
        raise InvalidAudio from None
    if start.tzinfo is None or end.tzinfo is None:
        raise InvalidAudio
    span = end - start
    if size > MAX_INPUT or span > duration(MAX_FRAMES) + TOLERANCE:
        raise InputTooLarge
    if span < duration(RATE) - TOLERANCE:
        raise InvalidAudio
    return start, span, TOLERANCE


async def receive_source(
    channel: Frame, expected: int, source: IO[bytes], deadline: asyncio.Timeout
) -> str:
    """在单条连接上顺序写入匿名暂存文件，按实际收到的字节计算回执。"""
    if (
        set(channel) != {"endpoint", "key", "size"}
        or not re.fullmatch("ear-task-[0-9a-f]{32}", channel["endpoint"])
        or not re.fullmatch("[0-9a-f]{64}", channel["key"])
        or type(channel["size"]) is not int
        or channel["size"] != expected
        or not 0 < expected <= MAX_INPUT
    ):
        raise InvalidResult
    digest = hashlib.sha256()
    remaining = expected
    async with asyncio.timeout(5):
        reader, writer = await asyncio.open_unix_connection("\0" + channel["endpoint"])
    try:
        writer.write(bytes.fromhex(channel["key"]))
        await writer.drain()
        while remaining:
            async with asyncio.timeout(5):
                data = await reader.read(min(remaining, 64 * 1024))
            if not data:
                raise EOFError("truncated input")
            if source.write(data) != len(data):
                raise OSError("partial write")
            digest.update(data)
            remaining -= len(data)
            deadline.reschedule(asyncio.get_running_loop().time() + STALLED)
        async with asyncio.timeout(5):
            if await reader.read(1):
                raise InvalidResult
        return digest.hexdigest()
    finally:
        writer.close()
        await writer.wait_closed()


class SpeechWorker:
    service = "ear.processor"

    def __init__(
        self, link: Session, tools: Tools, peer: dict[str, str], pins: dict[str, str]
    ):
        self.link = link
        self.tools = tools
        self.pins = pins
        self.lock = asyncio.Lock()
        self.job: asyncio.Task[None] | None = None
        self.peer = peer

    async def call(self, target: str, method: str, args: Frame) -> Frame:
        if context_binding(self.link) != target:
            raise ServiceError("interrupted")
        result = await self.link.call(target, method, args)
        if context_binding(self.link) != target:
            raise ServiceError("interrupted")
        if not isinstance(result, dict):
            raise ServiceError("invalid-result")
        return cast(Frame, result)

    async def invoke(self, _i: int, params: Frame) -> Frame:
        binding = context_binding(self.link)
        args = params["arguments"]
        instance = params["caller"]["instance"]
        if (
            not binding
            or params["service"] != self.service
            or params["version"] != "2.0"
            or params["caller"]["module"] != "ear.core.main"
            or not isinstance(instance, str)
            or not instance
            or not isinstance(args, dict)
        ):
            raise ServiceError("processor-unavailable")
        args = cast(Frame, args)
        if params["method"] == "describe" and not args:
            return describe()
        if (
            params["method"] != "start"
            or set(args) != {"handle", "input"}
            or not isinstance(args["handle"], str)
            or not args["handle"]
            or not isinstance(args["input"], dict)
            or set(cast(Frame, args["input"]))
            != {
                "type",
                "format",
                "media_type",
                "started_at",
                "ended_at",
                "timezone",
                "file_size_bytes",
            }
        ):
            raise ServiceError("processor-unavailable")
        ctx: Frame = {"handle": args["handle"], **args["input"]}
        async with self.lock:
            # Core 每个绑定只派一件。新一轮不能接管旧绑定，也不等待丢失的终态回执。
            if context_binding(self.link) != binding:
                raise ServiceError("interrupted")
            await self.cancel_job()
            if context_binding(self.link) != binding:
                raise ServiceError("interrupted")
            self.job = asyncio.create_task(self.run(binding, ctx))
            return {"accepted": True}

    async def run(self, binding: str, ctx: Frame) -> None:
        auth = {"handle": ctx["handle"]}

        async def lost_binding() -> None:
            # 只等待宿主的本地绑定通知，不轮询 Core 或账号策略。
            while True:
                self.link.changed.clear()
                if context_binding(self.link) != binding:
                    return
                await self.link.changed.wait()

        async def consume() -> Frame:
            async with asyncio.timeout(STALLED) as deadline:
                return await process(deadline)

        async def process(deadline: asyncio.Timeout) -> Frame:
            start, span, tolerance = capture_clock(ctx)
            scratch = Path(self.link.resources["runtime"])
            total = ctx["file_size_bytes"]
            with TemporaryFile(dir=scratch) as source:
                channel = await self.call(binding, "open", auth)
                checksum = await receive_source(channel, total, source, deadline)
                receipt = auth | {"size": total, "sha256": checksum}
                deadline.reschedule(asyncio.get_running_loop().time() + STALLED)
                if await asyncio.to_thread(self.tools.pin) != self.pins:
                    raise ValueError("decoder identity changed")
                if context_binding(self.link) != binding:
                    raise ServiceError("interrupted")
                parts: list[Segment] = []

                def collect(segment: Segment) -> None:
                    if (
                        type(segment.first_frame) is not int
                        or type(segment.after_frame) is not int
                        or not 0
                        <= segment.first_frame
                        < segment.after_frame
                        <= MAX_FRAMES
                        or len(segment.pcm_s16le)
                        != 2 * (segment.after_frame - segment.first_frame)
                        or len(parts) >= 2
                    ):
                        raise InvalidAudio
                    parts.append(segment)

                frames = await decode_async(
                    self.tools,
                    source,
                    ctx["media_type"],
                    total,
                    scratch,
                    collect,
                    (span, tolerance),
                )
            if (
                type(frames) is not int
                or not RATE <= frames <= MAX_FRAMES
                or abs(span - duration(frames)) > tolerance
                or [(part.first_frame, part.after_frame) for part in parts]
                != ranges(frames)
            ):
                raise InvalidAudio
            rows = await self.candidates(binding, start, frames, parts, deadline)
            for row in rows:
                ack = await self.call(binding, "emit", auth | {"record": row})
                if set(ack) != {"received"} or ack["received"] is not True:
                    raise InvalidResult
            return receipt

        reason = None
        result = None
        watcher = asyncio.create_task(lost_binding())
        work = asyncio.create_task(consume())
        try:
            await asyncio.wait((watcher, work), return_when=asyncio.FIRST_COMPLETED)
            if watcher.done():
                # 同时完成时优先处理绑定失效。
                watcher.result()
                raise ServiceError("interrupted")
            result = work.result()
        except InputTooLarge:
            reason = "input-too-large"
        except InvalidResult:
            reason = "invalid-result"
        except InvalidAudio, OverflowError:
            reason = "invalid-input"
        except TimeoutError, ServiceError, RpcError, EOFError:
            reason = "interrupted"
        except OSError, ValueError, KeyError, TypeError, RuntimeError:
            reason = "processor-failed"
        finally:
            watcher.cancel()
            work.cancel()
            await asyncio.gather(watcher, work, return_exceptions=True)

        # 收拢监控与计算后只选一种终态。回执丢失不代表 Core 没有提交，不能补发 fail。
        if result is not None:
            method, payload = "complete", result
        elif reason in REJECTIONS:
            method, payload = (
                "reject",
                auth | {"reason": reason, "message": REJECTIONS[reason]},
            )
        else:
            method, payload = "fail", auth | {"reason": reason}
        try:
            await self.call(binding, method, payload)
        except ServiceError, RpcError, OSError, EOFError:
            pass

    async def cancel_job(self) -> None:
        if self.job:
            self.job.cancel()
            await asyncio.gather(self.job, return_exceptions=True)
            self.job = None

    async def candidates(
        self,
        binding: str,
        start: datetime,
        frames: int,
        parts: list[Segment],
        deadline: asyncio.Timeout,
    ) -> list[Frame]:
        voiced: list[bool] = []

        def progress() -> None:
            if context_binding(self.link) != binding:
                raise ServiceError("interrupted")
            deadline.reschedule(asyncio.get_running_loop().time() + MODEL_STALLED)

        async def admit(index: int, active: bool) -> None:
            if (
                type(index) is not int
                or index != len(voiced)
                or index >= len(parts)
                or active is not bool(parts[index].pcm_s16le.strip(b"\0"))
            ):
                raise InvalidResult
            progress()
            voiced.append(active)

        progress()
        rows = await transcribe(
            self.peer, Path(self.link.resources["runtime"]), parts, start, admit
        )
        # 与逐窗检查分离：提交前按本次实际准入的窗口、模型和原件时钟重建整批。
        try:
            validate(rows, start, self.peer["model"], frames, voiced)
        except ValueError, TypeError, KeyError, OverflowError:
            raise InvalidResult from None
        return rows


async def main() -> None:
    link = await Session.stdio(busy_type="overloaded")
    package = await asyncio.to_thread(inspect_speech, Path.cwd())
    peer, pins = package.peer, package.decoder
    tools = Tools(Path(pins["ffmpeg_path"]), Path(pins["ffprobe_path"]))
    worker = SpeechWorker(link, tools, peer, pins)

    async def initialize(settings: Frame) -> None:
        if settings or not context_binding(link):
            raise ValueError("expected Core")
        await asyncio.to_thread(tools.verify, pins)
        if await asyncio.to_thread(pin, Path(peer["path"]), peer["model"]) != peer:
            raise ValueError("worker changed")

    await link.run(
        "demo.speech.main",
        "0.5.0",
        initialize,
        worker.invoke,
        link.stopping.wait,
        worker.cancel_job,
    )


if __name__ == "__main__":
    asyncio.run(main())
