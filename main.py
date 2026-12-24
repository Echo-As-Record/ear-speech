#!/usr/bin/env -S python3 -ISB
"""单模块、单槽、短任务示例：Python 3.11+ 标准库，不导入 Ear 或 Tenon SDK。"""

import asyncio
import hashlib
import json
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MANIFEST = tomllib.loads((ROOT / "package.toml").read_text(encoding="utf-8"))
PACKAGE = MANIFEST["package"]
(MODULE,) = MANIFEST["modules"]
ID = f"{PACKAGE['namespace']}.{PACKAGE['id']}.{MODULE['id']}"
SPEC = MODULE["extensions"]["ear"]["processor"]
CORE, CONTEXT = "ear.core.main", "ear.task_context"
MAX_INPUT = 128 * 1024  # 示例业务限额，小于一个 1 MiB 窗口。
FRAME_LIMIT = 1024 * 1024


# 从这里改业务。输入只属于本次任务；不保存原文，不自选用户、来源或记录 ID。
def process(data: bytes, source: dict) -> list[dict]:
    text = data.decode("utf-8")
    return [
        {
            "type": "character_count",
            "evidence": "computed",
            "started_at": source["started_at"],
            "ended_at": source["ended_at"],
            "content": f"字符数：{len(text)}",
        }
    ]


class Interrupted(Exception):
    """结果未知或绑定失效：不重放，不自动改投。"""


def send(**fields):
    # 只有事件循环写 stdout；每条控制消息写完立刻刷新。
    frame = json.dumps({"jsonrpc": "2.0", **fields}, allow_nan=False).encode() + b"\n"
    if len(frame) > FRAME_LIMIT:
        raise ValueError("oversized frame")
    sys.stdout.buffer.write(frame)
    sys.stdout.buffer.flush()


def reject(key, code):
    send(id=key, error={"code": code, "message": "request rejected"})


def invalid_number(_):
    raise ValueError("non-finite number")


def unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate key")
    return obj


async def read_frame(reader):
    line = await reader.readline()
    if not line.endswith(b"\n") or len(line) > FRAME_LIMIT or b"\r" in line:
        raise ValueError("invalid transport frame")
    frame = json.loads(
        line.decode("utf-8"), object_pairs_hook=unique, parse_constant=invalid_number
    )
    if not isinstance(frame, dict) or frame.get("jsonrpc") != "2.0":
        raise ValueError("invalid envelope")
    if "id" in frame and (
        type(frame["id"]) is not int or not 1 <= frame["id"] <= 2**53 - 1
    ):
        raise ValueError("invalid id")
    if "method" in frame:
        if (
            not isinstance(frame["method"], str)
            or not isinstance(frame.get("params"), dict)
            or "result" in frame
            or "error" in frame
        ):
            raise ValueError("invalid request")
    elif "id" not in frame or ("result" in frame) == ("error" in frame):
        raise ValueError("invalid reply")
    return frame


async def read_window(window, size):
    if (
        type(window["size"]) is not int
        or window["size"] != size
        or not re.fullmatch(r"ear-task-[0-9a-f]{32}", window["endpoint"])
        or not re.fullmatch(r"[0-9a-f]{64}", window["key"])
    ):
        raise Interrupted
    async with asyncio.timeout(5):
        reader, writer = await asyncio.open_unix_connection("\0" + window["endpoint"])
        try:
            writer.write(bytes.fromhex(window["key"]))
            await writer.drain()
            data = await reader.readexactly(size)
            if await reader.read(1):
                raise Interrupted
            return data
        finally:
            writer.close()
            await writer.wait_closed()


class Module:
    """刻意只支持一个服务、一个必要依赖和一次在途调用；不是通用 RPC 库。"""

    def __init__(self):
        stamp = json.loads(
            (ROOT / "ear-delivery.json").read_bytes(), object_pairs_hook=unique
        )
        self.proof = stamp["proof"]  # 管理员暂存时生成，不属于开发者提交的两个文件。
        if not re.fullmatch(r"[a-f0-9]{64}", self.proof):
            raise ValueError("invalid proof")
        self.binding = None
        self.revision = -1
        self.outgoing = 0
        self.pending = None
        self.job = None
        self.parent = None
        self.ready = False

    def refresh(self, view):
        if view["service"] != CONTEXT or view["revision"] <= self.revision:
            return
        self.revision = view["revision"]
        self.binding = next(
            (
                item["id"]
                for item in view["bindings"]
                if item["provider"] == CORE and item["version"].startswith("1.")
            ),
            None,
        )

    async def request(self, method, params):
        if self.outgoing >= 2**53 - 1:
            raise Interrupted
        self.outgoing += 1
        self.pending = asyncio.get_running_loop().create_future()
        try:
            send(id=self.outgoing, method=method, params=params)
            async with asyncio.timeout(6):
                reply = await self.pending
        except (TimeoutError, asyncio.CancelledError):
            send(method="tenon.cancel", params={"id": self.outgoing})
            raise
        finally:
            self.pending = None
        if "error" in reply or not isinstance(reply.get("result"), dict):
            raise Interrupted
        return reply["result"]

    async def start(self, key, ticket):
        binding = self.binding

        async def call(method, args, **extra):
            if not binding or self.binding != binding:
                raise Interrupted
            result = await self.request(
                "tenon.call",
                {
                    "binding": binding,
                    "method": method,
                    "arguments": args,
                    "timeout_ms": 5000,
                    **extra,
                },
            )
            if self.binding != binding:
                raise Interrupted
            return result

        try:
            # 只有 accept 是 start 的子调用；响应 start 后，计算在独立任务中继续。
            source = await call(
                "accept", {"ticket": ticket, "proof": self.proof}, parent_id=key
            )
            auth = {"handle": source["handle"]}
            send(id=key, result={"accepted": True})
            self.parent = None
            if (
                source["type"] != "text_note"
                or source["format"] is not None
                or source["media_type"] != "text/plain"
            ):
                await call("fail", auth | {"reason": "invalid-input"})
                return
            size = source["file_size_bytes"]
            if type(size) is not int or size < 0:
                raise Interrupted
            if size > MAX_INPUT:
                await call("fail", auth | {"reason": "input-too-large"})
                return
            data = b""
            if size:
                window = await call("next", auth | {"offset": 0})
                data = await read_window(window, size)
            try:
                records = process(data, source)
            except UnicodeDecodeError:
                await call("fail", auth | {"reason": "invalid-input"})
                return
            # 回执不是落库保证。失联后由用户按原批次核对，不再发送第二份结果。
            await call(
                "complete",
                auth
                | {
                    "size": len(data),
                    "sha256": hashlib.sha256(data).hexdigest(),
                    "records": records,
                },
            )
        except (Interrupted, OSError, EOFError, KeyError, TypeError, ValueError):
            if self.parent is not None:
                reject(key, -32603)
        finally:
            self.parent = None

    def invoke(self, key, params):
        args = params["arguments"]
        if (
            params["service"] != SPEC["service"]
            or params["version"] != SPEC["version"]
            or params["method"] != "start"
            or params["caller"]["module"] != CORE
            or not params["caller"]["instance"]
            or not isinstance(args, dict)
            or set(args) != {"ticket"}
            or not isinstance(args["ticket"], str)
            or not args["ticket"]
        ):
            reject(key, -32602)
        elif not self.ready or not self.binding:
            reject(key, -32008)
        elif self.job and not self.job.done():
            reject(key, -32006)
        else:
            self.parent = key
            self.job = asyncio.create_task(self.start(key, args["ticket"]))

    async def run(self, reader):
        init = await read_frame(reader)
        params = init["params"]
        if (
            init["method"] != "tenon.initialize"
            or params["protocol"] != "1.0"
            or params["module"] != {"id": ID, "version": MODULE["version"]}
            or params["config"]
        ):
            raise ValueError("unexpected initialization")
        (view,) = params["dependencies"]
        self.refresh(view)
        if not self.binding:
            raise ValueError("missing Core binding")
        incoming = init["id"]
        send(id=incoming, result={})
        self.outgoing = 1
        send(id=1, method="tenon.ready", params={})
        try:
            while True:
                msg = await read_frame(reader)
                method, key = msg.get("method"), msg.get("id")
                if method is None:  # 响应编号与反向请求编号分开管理。
                    if not self.ready:
                        if key != 1 or msg.get("result") != {}:
                            raise Interrupted
                        self.ready = True
                    elif (
                        key == self.outgoing
                        and self.pending
                        and not self.pending.done()
                    ):
                        self.pending.set_result(msg)
                        await asyncio.sleep(
                            0
                        )  # 先让已完成的工作释放单槽，再读下一条请求。
                elif key is None:
                    if method == "tenon.services_changed":
                        self.refresh(msg["params"])
                    elif (
                        method == "tenon.cancel"
                        and msg["params"]["id"] == self.parent
                        and self.job
                    ):
                        self.job.cancel()
                else:
                    if type(key) is not int or not incoming < key <= 2**53 - 1:
                        raise ValueError("invalid request id")
                    incoming = key
                    if method == "tenon.shutdown":
                        break
                    if method == "tenon.invoke":
                        self.invoke(key, msg["params"])
                    else:
                        reject(key, -32601)
        finally:
            if self.job:
                self.job.cancel()
                await asyncio.gather(self.job, return_exceptions=True)
        send(id=incoming, result={})


async def main():
    reader = asyncio.StreamReader(limit=FRAME_LIMIT)
    loop = asyncio.get_running_loop()
    transport, _ = await loop.connect_read_pipe(
        lambda: asyncio.StreamReaderProtocol(reader), sys.stdin.buffer
    )
    try:
        await Module().run(reader)
    finally:
        transport.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (
        Interrupted,
        OSError,
        EOFError,
        KeyError,
        ValueError,
        TypeError,
        RecursionError,
    ):
        # 不回显原件、协议帧、凭据或私有路径。
        sys.exit("模块启动或通信失败，请检查暂存、权限和版本")
