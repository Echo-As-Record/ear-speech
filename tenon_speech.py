"""独立授权的短录音转写；复用解码函数，不消费可编辑的布局记录。"""

import asyncio
import hashlib
import re
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryFile
from typing import cast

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
    return link.select("ear.task_context", "ear.core.main", "2.0")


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


async def read_window(window: Frame, expected: int) -> bytes:
    address = window["endpoint"]
    if (
        not re.fullmatch("ear-task-[0-9a-f]{32}", address)
        or not re.fullmatch("[0-9a-f]{64}", window["key"])
        or type(window["size"]) is not int
        or window["size"] != expected
        or not 0 < expected <= 1024 * 1024
    ):
        raise ValueError("invalid window")
    async with asyncio.timeout(5):
        reader, writer = await asyncio.open_unix_connection("\0" + address)
        try:
            writer.write(bytes.fromhex(window["key"]))
            await writer.drain()
            data = await reader.readexactly(expected)
            if await reader.read(1):
                raise ValueError("window overflow")
            return data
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

    async def call(
        self, target: str, method: str, args: Frame, *, parent: int | None = None
    ) -> Frame:
        if context_binding(self.link) != target:
            raise ServiceError("interrupted")
        result = await self.link.call(target, method, args, parent=parent)
        if context_binding(self.link) != target:
            raise ServiceError("interrupted")
        if not isinstance(result, dict):
            raise ServiceError("invalid-result")
        return cast(Frame, result)

    async def invoke(self, i: int, params: Frame) -> Frame:
        binding = context_binding(self.link)
        args = params["arguments"]
        instance = params["caller"]["instance"]
        if (
            not binding
            or params["service"] != self.service
            or params["version"] != "1.0"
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
            or set(args) != {"ticket"}
            or not isinstance(args["ticket"], str)
            or not args["ticket"]
        ):
            raise ServiceError("processor-unavailable")
        async with self.lock:
            ctx = await self.call(
                binding, "accept", {"ticket": args["ticket"]}, parent=i
            )
            if (
                set(ctx)
                != {
                    "handle",
                    "type",
                    "format",
                    "media_type",
                    "started_at",
                    "ended_at",
                    "timezone",
                    "file_size_bytes",
                }
                or not isinstance(ctx["handle"], str)
                or not ctx["handle"]
            ):
                raise ServiceError("invalid-result")
            # Core 同时只派一件；新票据已核准后才可结束上一次迟迟未返回的调用。
            # 等旧任务的本地清理完成再启动新任务，不能因旧回执丢失而永远忙碌。
            await self.cancel_job()
            if context_binding(self.link) != binding:
                raise ServiceError("interrupted")
            self.job = asyncio.create_task(self.run(binding, ctx))
            return {"accepted": True}

    async def run(self, binding: str, ctx: Frame) -> None:
        auth = {"handle": ctx["handle"]}
        decoding = asyncio.Event()

        async def monitor() -> None:
            loop = asyncio.get_running_loop()
            heartbeat = loop.time() + 20
            while True:
                await asyncio.sleep(1)
                if loop.time() >= heartbeat:
                    await self.call(binding, "heartbeat", auth)
                    heartbeat = loop.time() + 20
                elif decoding.is_set():
                    # 检查不会续期或伪造读进度。撤权、失联或绑定变化使后台解码退出。
                    await self.check(binding, auth)

        async def consume() -> Frame:
            # 只有原件读取、验证、进入识别和有序窗口重置时限；心跳与轮询不能续它。
            async with asyncio.timeout(STALLED) as deadline:
                return await process(deadline)

        async def process(deadline: asyncio.Timeout) -> Frame:
            start, span, tolerance = capture_clock(ctx)
            scratch = Path(self.link.resources["runtime"])
            total = ctx["file_size_bytes"]
            digest = hashlib.sha256()
            with TemporaryFile(dir=scratch) as source:
                offset = 0
                while offset < total:
                    window = await self.call(binding, "next", auth | {"offset": offset})
                    data = await read_window(window, min(1024 * 1024, total - offset))
                    if source.write(data) != len(data):
                        raise OSError("partial write")
                    digest.update(data)
                    offset += len(data)
                    deadline.reschedule(asyncio.get_running_loop().time() + STALLED)
                receipt = auth | {"size": offset, "sha256": digest.hexdigest()}
                verified = await self.call(binding, "verify", receipt)
                if set(verified) != {"verified"} or verified["verified"] is not True:
                    raise InvalidResult
                deadline.reschedule(asyncio.get_running_loop().time() + STALLED)
                if await asyncio.to_thread(self.tools.pin) != self.pins:
                    raise ValueError("decoder identity changed")
                await self.check(binding, auth)
                decoding.set()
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
            rows = await self.candidates(binding, auth, start, frames, parts, deadline)
            return receipt | {"records": rows}

        reason = None
        result = None
        watcher = asyncio.create_task(monitor())
        work = asyncio.create_task(consume())
        try:
            await asyncio.wait((watcher, work), return_when=asyncio.FIRST_COMPLETED)
            if watcher.done():
                # 同时完成时优先处理撤权、失联等监控异常。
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

    async def check(self, binding: str, auth: Frame) -> None:
        if await self.call(binding, "check", auth) != {}:
            raise ServiceError("processor-unavailable")

    async def candidates(
        self,
        binding: str,
        auth: Frame,
        start: datetime,
        frames: int,
        parts: list[Segment],
        deadline: asyncio.Timeout,
    ) -> list[Frame]:
        voiced: list[bool] = []

        async def approve() -> None:
            await self.check(binding, auth)
            deadline.reschedule(asyncio.get_running_loop().time() + MODEL_STALLED)

        async def admit(index: int, active: bool) -> None:
            if (
                type(index) is not int
                or index != len(voiced)
                or index >= len(parts)
                or active is not bool(parts[index].pcm_s16le.strip(b"\0"))
            ):
                raise InvalidResult
            await approve()
            voiced.append(active)

        await approve()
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
        "0.4.0",
        initialize,
        worker.invoke,
        link.stopping.wait,
        worker.cancel_job,
    )


if __name__ == "__main__":
    asyncio.run(main())
