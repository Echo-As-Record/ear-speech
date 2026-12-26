"""离线验证容器、PCM 时钟和受限进程；真实解码见 tests/audio.py。"""

import asyncio
import io
import json
import subprocess
import sys
import time
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile
from threading import Event
from typing import Any
from unittest import IsolatedAsyncioTestCase, TestCase

from modules.ambient import child
from modules.ambient.container import aac_track, mp4_boxes, wav_track
from modules.ambient.decoder import InvalidAudio, Tools, decode, decode_async
from modules.ambient.pcm import MAX_INPUT, RATE, duration
from tests.audio import tone


class ContainerTests(TestCase):
    def test_frame_duration_rounds_to_nearest_even_microsecond(self) -> None:
        self.assertEqual(duration(1), timedelta(microseconds=62))
        self.assertEqual(duration(3), timedelta(microseconds=188))

    def test_wav_extent_and_forged_lengths(self) -> None:
        valid = tone(RATE)
        self.assertEqual(wav_track(io.BytesIO(valid), len(valid)).frames, RATE)
        for raw in [
            valid[:-1],
            valid + b"x",
            valid[:20] + b"\x03\x00" + valid[22:],
            tone(RATE - 1),
            tone(RATE, channels=3),
            tone(8000, 8000),
        ]:
            with self.assertRaises(ValueError):
                wav_track(io.BytesIO(raw), len(raw))

    def test_mp4_requires_unique_local_extents(self) -> None:
        def box(kind: bytes) -> bytes:
            return (16).to_bytes(4, "big") + kind + bytes(8)

        data = box(b"ftyp") + box(b"mdat") + box(b"moov")
        self.assertEqual(mp4_boxes(io.BytesIO(data), len(data)), ((24, 32), (40, 48)))
        for value in (
            data[:-1],
            data + box(b"moof"),
            data + box(b"mdat"),
            box(b"mdat") + data,
        ):
            with self.assertRaises(ValueError):
                mp4_boxes(io.BytesIO(value), len(value))

    def test_aac_packet_sequence_and_padding(self) -> None:
        stream = {
            "codec_type": "audio",
            "codec_name": "aac",
            "profile": "LC",
            "channels": 1,
            "start_pts": 0,
            "sample_rate": "16000",
            "time_base": "1/16000",
            "duration_ts": RATE,
        }
        packets: list[dict[str, Any]] = [
            {
                "pos": str(i),
                "size": "1",
                "pts": i * 1024,
                "duration": min(1024, RATE - i * 1024),
            }
            for i in range(16)
        ]

        def track(s: dict[str, Any], ps: list[dict[str, Any]]):
            return aac_track(
                bytearray(json.dumps({"streams": [s], "packets": ps}).encode()),
                io.BytesIO(),
                ((0, 16), (0, 0)),
            )

        self.assertEqual(track(stream, packets).full_frames, 16384)
        for bad in [
            {"codec_name": "alac"},
            {"channels": 3},
            {"duration_ts": 15999},
            {"profile": "HE-AAC"},
            {"time_base": "1/8000"},
        ]:
            with self.assertRaises(ValueError):
                track(stream | bad, packets)
        for wrong in [
            {"pos": "3"},
            {"pts": 8},
            {"duration": 500},
            {"side_data_list": [{"side_data_type": "unsupported"}]},
        ]:
            with self.assertRaises(ValueError):
                track(stream, [packets[0] | wrong, *packets[1:]])


class ChildTests(IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.base = Path(self.enterContext(TemporaryDirectory(dir="/var/tmp")))
        self.tools = Tools(self.base / "ffmpeg", self.base / "ffprobe")
        self.input = self.enterContext(TemporaryFile(dir=self.base))
        self.pcm = self.enterContext(TemporaryFile(dir=self.base))
        body = tone(RATE)
        self.size = len(body)
        self.input.write(body)

    def stub(self, code: str) -> None:
        self.tools.ffmpeg.write_text(
            f"#!{sys.executable} -IS\nimport os,sys,time,resource\n" + code
        )
        self.tools.ffmpeg.chmod(0o700)

    def test_only_readonly_fd_bounded_clean_child(self) -> None:
        self.stub("""import fcntl
assert fcntl.fcntl(0,fcntl.F_GETFL)&os.O_ACCMODE==os.O_RDONLY
assert 'HOME' not in os.environ and 'PATH' not in os.environ
assert resource.getrlimit(resource.RLIMIT_FSIZE)[0]==0
assert resource.getrlimit(resource.RLIMIT_AS)[0]<=512<<20
assert resource.getrlimit(resource.RLIMIT_CPU)[0]<=25
assert os.getcwd()=='/' and os.read(0,4)==b'RIFF'
sys.stdout.buffer.write(bytes(32000))""")
        self.assertEqual(
            decode(
                self.tools,
                self.input,
                "audio/wav",
                self.size,
                self.pcm,
                Event(),
            ),
            RATE,
        )

        self.assertEqual(self.pcm.read(), bytes(2 * RATE))

    def test_pcm_target_must_be_anonymous_and_empty(self) -> None:
        self.pcm.write(b"previous")
        with (self.base / "named").open("w+b") as named:
            for output in (named, self.pcm):
                with self.assertRaisesRegex(ValueError, "anonymous"):
                    decode(
                        self.tools, self.input, "audio/wav", self.size, output, Event()
                    )

    def test_launcher_limit_failure_has_a_private_exit_code(self) -> None:
        # 只在一次性解释器内注入系统调用失败，避免改变测试进程的硬限制。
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
            capture_output=True,
            check=False,
            timeout=5,
        )
        self.assertEqual(result.returncode, child.LAUNCH_FAILED)
        self.assertEqual((result.stdout, result.stderr), (b"", b""))

    def test_exec_failure_is_not_invalid_audio(self) -> None:
        self.tools.ffmpeg.write_bytes(b"not an executable")
        self.tools.ffmpeg.chmod(0o700)
        with self.assertRaisesRegex(RuntimeError, "decoder launch failed"):
            decode(
                self.tools,
                self.input,
                "audio/wav",
                self.size,
                self.pcm,
                Event(),
            )

    def test_reject_short_overrun_and_late_nonzero_exit(self) -> None:
        for n, exit_code in ((31998, 0), (32001, 0), (32000, 2)):
            self.stub(f"sys.stdout.buffer.write(bytes({n}));sys.exit({exit_code})")
            with self.assertRaises(InvalidAudio):
                decode(
                    self.tools,
                    self.input,
                    "audio/wav",
                    self.size,
                    self.enterContext(TemporaryFile(dir=self.base)),
                    Event(),
                )

    def test_reject_time_and_input_before_exec(self) -> None:
        for size in (MAX_INPUT + 1, self.size - 1, self.size):
            with self.assertRaises(InvalidAudio):
                decode(
                    self.tools,
                    self.input,
                    "audio/wav",
                    size,
                    self.pcm,
                    Event(),
                    clock=(timedelta(seconds=2), timedelta(milliseconds=1)),
                )

    def test_timeout_reaps_worker(self) -> None:
        self.stub("time.sleep(15)")
        start = time.monotonic()
        with self.assertRaises(TimeoutError):
            decode(
                self.tools,
                self.input,
                "audio/wav",
                self.size,
                self.pcm,
                Event(),
                budget=0.25,
            )
        self.assertLess(time.monotonic() - start, 4)

    async def test_cancellation_reaps_child_before_return(self) -> None:
        self.stub(
            f"open('{self.base}/pid-'+str(os.getpid()),'wb').close();time.sleep(15)"
        )
        task = asyncio.create_task(
            decode_async(
                self.tools,
                self.input,
                "audio/wav",
                self.size,
                self.pcm,
                (timedelta(seconds=1), timedelta(0)),
            )
        )
        try:
            async with asyncio.timeout(4):
                while not (markers := list(self.base.glob("pid-*"))):
                    await asyncio.sleep(0.02)
            pid = markers[0].name.removeprefix("pid-")
        finally:
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertFalse((Path("/proc") / pid).exists())

    def test_binary_pin_and_protocols_checked(self) -> None:
        self.stub('print("Supported file protocols: Input: fd pipe Output: fd pipe")')
        self.tools.ffprobe.write_bytes(self.tools.ffmpeg.read_bytes())
        self.tools.ffprobe.chmod(0o700)
        pins = self.tools.pin()
        self.tools.verify(pins)
        self.stub('print("file")')
        with self.assertRaises(ValueError):
            self.tools.verify(pins)
        with self.assertRaises(ValueError):
            self.tools.verify(self.tools.pin())
