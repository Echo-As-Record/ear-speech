"""只使用本地合成原件，核对单次连接、凭据、长度和摘要。"""

import asyncio
import hashlib
import io
import secrets
from typing import Any
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from modules.ambient.source import receive_source


class InputStreamTests(IsolatedAsyncioTestCase):
    async def test_exact_size_and_digest_over_one_connection(self) -> None:
        data = bytes(range(256)) * 5001
        for payload in (data, data[:-1], data + b"x"):
            with self.subTest(size=len(payload)):
                await self.receive(data, payload)

    async def receive(self, data: bytes, payload: bytes) -> None:
        channel: dict[str, Any] = {
            "endpoint": "ear-task-" + secrets.token_hex(16),
            "size": len(data),
            "key": secrets.token_hex(32),
        }
        calls = 0

        async def serve(
            reader: asyncio.StreamReader, writer: asyncio.StreamWriter
        ) -> None:
            nonlocal calls
            calls += 1
            try:
                assert await reader.readexactly(32) == bytes.fromhex(channel["key"])
                writer.write(payload)
                await writer.drain()
            finally:
                writer.close()
                await writer.wait_closed()

        out = io.BytesIO()
        async with (
            await asyncio.start_unix_server(serve, "\0" + channel["endpoint"]),
            asyncio.timeout(10) as timeout,
        ):
            if len(payload) == len(data):
                self.assertEqual(
                    await receive_source(channel, len(data), out, timeout),
                    hashlib.sha256(data).hexdigest(),
                )
                self.assertEqual(out.getvalue(), data)
            else:
                with self.assertRaises((EOFError, ValueError)):
                    await receive_source(channel, len(data), out, timeout)
        self.assertEqual(calls, 1)

    async def test_invalid_channel_never_connects(self) -> None:
        channel: dict[str, Any] = {
            "endpoint": "ear-task-" + secrets.token_hex(16),
            "size": 1,
            "key": secrets.token_hex(32),
        }
        with patch("asyncio.open_unix_connection") as connect:
            async with asyncio.timeout(2) as timeout:
                for change in (
                    {"size": 2},
                    {"size": True},
                    {"key": "bad"},
                    {"key": None},
                    {"endpoint": 1},
                    {"offset": 0},
                    {"endpoint": "invalid"},
                ):
                    with self.assertRaises(ValueError):
                        await receive_source(channel | change, 1, io.BytesIO(), timeout)
            connect.assert_not_called()
