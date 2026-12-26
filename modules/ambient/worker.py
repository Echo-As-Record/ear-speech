"""只在当前录音的子进程内加载 PyTorch；与宿主的控制流分开。"""

import asyncio
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryFile
from typing import IO, Any, cast

if __name__ == "__main__":
    root = Path(__file__).resolve().parents[2]
    sys.path[:0] = [str(root), str(root / "packages")]

from modules.ambient import panns
from modules.ambient.processor import MAX_BYTES, MAX_RECORDS, process


async def infer(
    pcm: IO[bytes],
    frames: int,
    start: datetime,
    settings: dict[str, Any],
    scratch: Path,
) -> list[dict[str, Any]]:
    """只传只读 PCM、时间和本次设置，不传账号、句柄、原件连接或凭据。"""
    request = json.dumps(
        [frames, start.isoformat(), settings], allow_nan=False
    ).encode()
    with open_pcm(pcm) as data, TemporaryFile(dir=scratch) as result:
        child = await asyncio.create_subprocess_exec(
            sys.executable,
            "-ISB",
            str(Path(__file__).resolve()),
            str(data.fileno()),
            pass_fds=(data.fileno(),),
            stdin=asyncio.subprocess.PIPE,
            stdout=result,
            stderr=asyncio.subprocess.DEVNULL,
            cwd=scratch,
            env={"HOME": str(scratch), "TMPDIR": str(scratch)},
        )
        try:
            await child.communicate(request)
            if child.returncode != 0:
                raise RuntimeError("inference failed")
        finally:
            if child.returncode is None:
                child.kill()
                await child.wait()
        if result.tell() > MAX_BYTES + MAX_RECORDS + 1:
            raise ValueError("oversized result")
        result.seek(0)
        rows: object = json.load(result)
        if (
            not isinstance(rows, list)
            or len(cast(list[object], rows)) > MAX_RECORDS
            or not all(isinstance(r, dict) for r in cast(list[object], rows))
        ):
            raise ValueError("invalid result")
        return cast(list[dict[str, Any]], rows)


def open_pcm(pcm: IO[bytes]) -> IO[bytes]:
    return open(f"/proc/self/fd/{pcm.fileno()}", "rb", buffering=0)


if __name__ == "__main__":
    count, origin, snapshot = json.load(sys.stdin)
    with os.fdopen(int(sys.argv[1]), "rb") as stream:
        records = process(
            stream, count, datetime.fromisoformat(origin), snapshot, panns.session()
        )
    json.dump(
        records, sys.stdout, allow_nan=False, ensure_ascii=False, separators=(",", ":")
    )
