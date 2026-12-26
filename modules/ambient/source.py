"""读取 Core 为当前任务开放的一次性原件流。"""

import asyncio
import hashlib
import re
from typing import IO, Any

from .pcm import MAX_INPUT

STALLED = 45.0


async def receive_source(
    channel: dict[str, Any], expected: int, source: IO[bytes], deadline: asyncio.Timeout
) -> str:
    """在单条连接上顺序写入匿名暂存文件，按实际收到的字节计算回执。"""
    if (
        set(channel) != {"endpoint", "key", "size"}
        or not isinstance(channel["endpoint"], str)
        or not re.fullmatch("ear-task-[0-9a-f]{32}", channel["endpoint"])
        or not isinstance(channel["key"], str)
        or not re.fullmatch("[0-9a-f]{64}", channel["key"])
        or type(expected) is not int
        or type(channel["size"]) is not int
        or channel["size"] != expected
        or not 0 < expected <= MAX_INPUT
    ):
        raise ValueError("invalid source stream")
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
                raise ValueError("invalid source stream")
        return digest.hexdigest()
    finally:
        writer.close()
        await writer.wait_closed()
