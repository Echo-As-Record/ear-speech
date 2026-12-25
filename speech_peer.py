"""单任务、单识别进程；最多两窗。不保留进程、任务数据或重试路径。"""

import asyncio
import hashlib
import json
import os
import stat
from collections.abc import Awaitable, Callable
from datetime import datetime
from pathlib import Path
from typing import Any, cast

if __package__:
    from .audio_decoder import Segment
    from .speech_contract import (
        FIXTURE,
        MAX_BATCH,
        MAX_ROWS,
        MODEL,
        candidate,
        validate,
    )
else:  # Tenon 独立交付包保留原有扁平布局。
    from audio_decoder import Segment
    from speech_contract import (
        FIXTURE,
        MAX_BATCH,
        MAX_ROWS,
        MODEL,
        candidate,
        validate,
    )


def pin(path: Path, model: str) -> dict[str, str]:
    info = path.lstat()
    if (
        model not in (MODEL, FIXTURE)
        or not path.is_absolute()
        or path.resolve() != path
        or not stat.S_ISREG(info.st_mode)
        or info.st_mode & 0o6022
        or not os.access(path, os.X_OK)
    ):
        raise ValueError("invalid trusted worker")
    with path.open("rb") as f:
        return {
            "path": str(path),
            "sha256": hashlib.file_digest(f, "sha256").hexdigest(),
            "model": model,
        }


def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError
    return value


async def receive(reader: asyncio.StreamReader) -> dict[str, Any]:
    line = await reader.readline()
    if len(line) > MAX_BATCH or not line.endswith(b"\n") or b"\r" in line:
        raise ValueError
    try:
        value = json.loads(line.decode("utf-8"), object_pairs_hook=unique)
    except RecursionError:
        raise ValueError("nested reply") from None
    if not isinstance(value, dict):
        raise TypeError
    return cast(dict[str, Any], value)


async def _settle[T](task: asyncio.Task[T]) -> bool:
    # 停机、撤权与超时可以同时到达。不能把取消传播给创建或回收子进程的操作。
    cancelled = False
    while not task.done():
        try:
            await asyncio.wait((task,))
        except asyncio.CancelledError:
            cancelled = True
    return cancelled


async def stop(process: asyncio.subprocess.Process) -> None:
    if process.returncode is None:
        try:
            process.kill()
        except ProcessLookupError:
            pass
    if process.stdin:
        process.stdin.close()

    async def reap() -> None:
        if process.stdout:
            while await process.stdout.read(65536):
                pass
        await process.wait()

    cleanup = asyncio.create_task(reap())
    cancelled = await _settle(cleanup)
    cleanup.result()
    if cancelled:
        raise asyncio.CancelledError


READY_TIMEOUT = 60.0
WINDOW_TIMEOUT = 60.0
CLOSE_TIMEOUT = 8.0
Admit = Callable[[int, bool], Awaitable[None]]


async def launch(path: Path, scratch: Path) -> asyncio.subprocess.Process:
    spawn = asyncio.create_task(
        asyncio.create_subprocess_exec(
            str(path),
            cwd=scratch,
            env={},
            close_fds=True,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            limit=MAX_BATCH,
        )
    )
    if await _settle(spawn):
        if not spawn.cancelled() and spawn.exception() is None:
            await stop(spawn.result())
        raise asyncio.CancelledError
    return spawn.result()


async def transcribe(
    worker: dict[str, str],
    scratch: Path,
    parts: list[Segment],
    start: datetime,
    admit: Admit,
) -> list[dict[str, Any]]:
    model = worker["model"]
    path = Path(worker["path"])
    if await asyncio.to_thread(pin, path, model) != worker:
        raise ValueError("worker identity changed")
    if not 1 <= len(parts) <= 2:
        raise ValueError("invalid window count")
    process = None
    try:
        async with asyncio.timeout(READY_TIMEOUT):
            process = await launch(path, scratch)
            reader = process.stdout
            writer = process.stdin
            assert reader and writer
            hello = await receive(reader)
            if hello.get("model") != model or hello.get("ready") is not True:
                raise ValueError("invalid handshake")
        rows: list[dict[str, Any]] = []
        voiced: list[bool] = []
        peer_index = 0
        for index, part in enumerate(parts):
            frames = part.after_frame - part.first_frame
            if not 16000 <= frames <= 480000 or len(part.pcm_s16le) != 2 * frames:
                raise ValueError
            active = bool(part.pcm_s16le.strip(b"\0"))
            await admit(index, active)
            voiced.append(active)
            if not active:
                continue
            header: dict[str, Any] = {"index": peer_index, "frames": frames}
            async with asyncio.timeout(WINDOW_TIMEOUT):
                writer.write(json.dumps(header).encode() + b"\n")
                writer.write(part.pcm_s16le)
                await writer.drain()
                response = await receive(reader)
            if (
                type(response.get("index")) is not int
                or response["index"] != peer_index
                or "batch" in response
                or response.get("status") != "complete"
                or not isinstance(response.get("segments"), list)
            ):
                raise ValueError("incomplete speech reply")
            turns = cast(list[dict[str, Any]], response["segments"])
            if not turns or len(rows) + len(turns) > MAX_ROWS:
                raise ValueError
            for turn in turns:
                rows.append(
                    candidate(
                        start, model, index, (part.first_frame, part.after_frame), turn
                    )
                )
            # 首窗自身的顺序、重复项和总量也要在向对端交付下一窗之前检查。
            if index + 1 < len(parts):
                validate(rows, start, model, part.after_frame, voiced)
            peer_index += 1
        validate(rows, start, model, parts[-1].after_frame, voiced)
        async with asyncio.timeout(CLOSE_TIMEOUT):
            writer.close()
            if await reader.read(1) or await process.wait() != 0:
                raise ValueError("unclean speech exit")
        return rows
    finally:
        if process is not None:
            await stop(process)
