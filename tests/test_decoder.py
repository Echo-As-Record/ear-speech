"""通过受限子进程替身验证解码边界；真实工具另见 tests/audio.py。"""

import asyncio
import io
import json
import os
import subprocess
import sys
import time
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile
from typing import Any
from unittest import IsolatedAsyncioTestCase, TestCase

from modules.ambient import child
from modules.ambient.decoder import InvalidAudio, decode
from modules.ambient.pcm import MAX_INPUT, RATE, duration
from tests.audio import tone


class ClockTests(TestCase):
    def test_frame_duration_rounds_to_nearest_even_microsecond(self) -> None:
        self.assertEqual(duration(1), timedelta(microseconds=62))
        self.assertEqual(duration(3), timedelta(microseconds=188))


class DecodeTests(IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.base = Path(self.enterContext(TemporaryDirectory(dir="/var/tmp")))
        self.body = tone(2 * RATE)
        self.media = "audio/wav"
        self.track: dict[str, Any] = {
            "codec_type": "audio",
            "codec_name": "pcm_s16le",
            "sample_rate": "16000",
            "time_base": "1/16000",
            "duration_ts": 2 * RATE,
            "channels": 1,
        }
        self.probe({"streams": [self.track]})
        self.stub("ffmpeg", "sys.stdout.buffer.write(bytes(64000))")

    def stub(self, name: str, code: str) -> None:
        path = self.base / name
        path.write_text(f"#!{sys.executable} -IS\nimport os,sys,time,resource\n" + code)
        path.chmod(0o700)

    def probe(self, result: dict[str, Any]) -> None:
        self.stub("ffprobe", f"print({json.dumps(result)!r})")

    async def convert(
        self, span: timedelta = timedelta(seconds=2), *, budget: float = 5
    ) -> int:
        with TemporaryFile(dir=self.base) as src, TemporaryFile(dir=self.base) as pcm:
            src.write(self.body)
            frames = await decode(
                src,
                self.media,
                len(self.body),
                pcm,
                span,
                bin_dir=self.base,
                budget=budget,
            )
            self.assertEqual(pcm.read(), bytes(2 * frames))
            return frames

    async def test_tolerance_inclusive_and_only_trim(self) -> None:
        for ms, expected in ((1900, 30400), (2000, 32000), (2100, 32000)):
            self.assertEqual(await self.convert(timedelta(milliseconds=ms)), expected)
        for us in (1899999, 2100001):
            with self.assertRaisesRegex(InvalidAudio, "clock mismatch"):
                await self.convert(timedelta(microseconds=us))
        self.assertEqual(await self.convert(timedelta(microseconds=1999999)), 31999)

    async def test_reject_bad_extent_before_starting_tools(self) -> None:
        (self.base / "ffprobe").chmod(0o600)
        valid = self.body
        for body, media in (
            (b"x", "audio/wav"),
            (valid[:-1], "audio/wav"),
            (valid + b"x", "audio/wav"),
            (valid, "audio/mp4"),
            (valid, "audio/other"),
            (b"\x00\x00\x00\x10ftyp" + bytes(7), "audio/mp4"),
            (b"\x00\x00\x00\x01ftyp" + bytes(7), "audio/mp4"),
        ):
            self.body, self.media = body, media
            with self.assertRaises(InvalidAudio):
                await self.convert()
        with TemporaryFile() as src, TemporaryFile() as pcm:
            src.write(valid)
            for size in (MAX_INPUT + 1, len(valid) - 1):
                with self.assertRaises(InvalidAudio):
                    await decode(
                        src,
                        "audio/wav",
                        size,
                        pcm,
                        timedelta(seconds=2),
                        bin_dir=self.base,
                    )

    async def test_reject_bad_track(self) -> None:
        cases: tuple[list[dict[str, Any]], ...] = (
            [],
            [self.track, self.track],
            [{}],
            *(
                [self.track | bad]
                for bad in (
                    {"codec_type": "video"},
                    {"codec_name": "alac"},
                    {"channels": 3},
                    {"duration_ts": RATE - 1},
                    {"time_base": "1/8000"},
                    {"sample_rate": "bad"},
                )
            ),
        )
        for tracks in cases:
            self.probe({"streams": tracks})
            with self.assertRaises(InvalidAudio):
                await self.convert()
        self.stub("ffprobe", "print('not json')")
        with self.assertRaises(InvalidAudio):
            await self.convert()

    async def test_aac_delay_padding_and_gap(self) -> None:
        self.media = "audio/mp4"
        self.body = b"\x00\x00\x00\x10ftyp" + bytes(8)
        track = self.track | {
            "codec_name": "aac",
            "profile": "LC",
            "start_pts": 2112,
            "duration_ts": 33792,
        }
        packets: list[dict[str, Any]] = [
            {"pts": i * 1024, "duration": 1024} for i in range(33)
        ]
        packets[0]["side_data_list"] = [{"skip_samples": 2112, "discard_padding": 0}]
        tags = {"iTunSMPB": " 00000000 00000840 00000170 0000000000007A50"}
        info: dict[str, Any] = {
            "streams": [track],
            "packets": packets,
            "format": {"tags": tags},
        }
        self.probe(info)
        self.stub("ffmpeg", "sys.stdout.buffer.write(bytes(31680 * 2))")
        self.assertEqual(await self.convert(), 31312)
        changes: tuple[dict[str, Any], ...] = (
            {"format": {}},
            {"streams": [track | {"profile": "HE-AAC"}]},
            {"packets": packets[:-1]},
            {"packets": [packets[0], packets[1] | {"pts": 1030}, *packets[2:]]},
        )
        for change in changes:
            self.probe(info | change)
            with self.assertRaises(InvalidAudio):
                await self.convert()

    async def test_only_readonly_fd_bounded_clean_child(self) -> None:
        self.stub(
            "ffmpeg",
            """import fcntl
assert fcntl.fcntl(0,fcntl.F_GETFL)&os.O_ACCMODE==os.O_RDONLY
assert 'HOME' not in os.environ and 'PATH' not in os.environ
assert resource.getrlimit(resource.RLIMIT_FSIZE)[0]==0
assert resource.getrlimit(resource.RLIMIT_AS)[0]<=512<<20
assert resource.getrlimit(resource.RLIMIT_CPU)[0]<=25
assert os.getcwd()=='/' and os.read(0,4)==b'RIFF'
sys.stdout.buffer.write(bytes(64000))""",
        )
        self.assertEqual(await self.convert(), 2 * RATE)

    async def test_pcm_target_must_be_anonymous_and_empty(self) -> None:
        with TemporaryFile() as pcm, (self.base / "named").open("w+b") as named:
            pcm.write(b"previous")
            for output in (named, pcm):
                with self.assertRaisesRegex(ValueError, "anonymous"):
                    await decode(
                        io.BytesIO(),
                        "audio/wav",
                        1,
                        output,
                        timedelta(seconds=2),
                        bin_dir=self.base,
                    )

    def test_launcher_limit_failure_has_a_private_exit_code(self) -> None:
        result = subprocess.run(
            [
                sys.executable,
                "-IBS",
                "-c",
                """
import os, resource, runpy, sys
def deny(*args):
    raise OSError('private failure')
resource.setrlimit = deny
os.execve = lambda *args: os._exit(9)
runpy.run_path(sys.argv[1], run_name='__main__')
""",
                child.__file__,
            ],
            env={},
            check=False,
            capture_output=True,
            timeout=5,
        )
        self.assertEqual(result.returncode, child.LAUNCH_FAILED)
        self.assertEqual((result.stdout, result.stderr), (b"", b""))

    async def test_exec_failure_is_not_invalid_audio(self) -> None:
        (self.base / "ffmpeg").write_bytes(b"not an executable")
        with self.assertRaisesRegex(RuntimeError, "decoder launch failed"):
            await self.convert()

    async def test_reject_short_overrun_and_late_nonzero_exit(self) -> None:
        for n, code in ((63998, 0), (64001, 0), (64000, 2), (1048576, 0)):
            self.stub("ffmpeg", f"sys.stdout.buffer.write(bytes({n}));sys.exit({code})")
            with self.assertRaises(InvalidAudio):
                await self.convert()

    async def test_timeout_reaps_worker(self) -> None:
        self.stub("ffmpeg", "time.sleep(15)")
        start = time.monotonic()
        with self.assertRaises(TimeoutError):
            await self.convert(budget=0.25)
        self.assertLess(time.monotonic() - start, 4)

    async def test_cancellation_reaps_child_before_return(self) -> None:
        for name in ("ffmpeg", "ffprobe"):
            self.stub(
                name,
                f"open('{self.base}/{name}-'+str(os.getpid()),'wb').close();time.sleep(15)",
            )
            task = asyncio.create_task(self.convert())
            try:
                async with asyncio.timeout(4):
                    while not (markers := list(self.base.glob(f"{name}-*"))):
                        await asyncio.sleep(0.02)
                pid = int(markers[0].name.split("-")[1])
            finally:
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            with self.assertRaises(ProcessLookupError):
                os.kill(pid, 0)
