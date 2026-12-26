"""受限 FFprobe 读取音轨和时钟；FFmpeg 输出 16 kHz 单声道 PCM16。"""

import asyncio
import io
import json
import os
import stat
import sys
from datetime import timedelta
from pathlib import Path
from typing import IO, Any

from .child import LAUNCH_FAILED
from .pcm import MAX_INPUT, MAX_SECONDS, RATE, duration

DURATION_TOLERANCE_MS = 100
BIN = Path(__file__).resolve().parent / "bin"
_FLAGS = ("-hide_banner", "-loglevel", "error", "-max_alloc", "16777216")
_STREAM = "stream=codec_type,codec_name,profile,channels,sample_rate,time_base,start_pts,duration_ts"
_AAC = ":packet=pts,duration:packet_side_data=skip_samples,discard_padding:format_tags=iTunSMPB"


class InvalidAudio(ValueError):
    """原件不适用；不得向外暴露工具输出或本地路径。"""


def _check_extent(source: IO[bytes], size: int, media: str) -> None:
    """FFmpeg 可以成功解码被截断的尾部元数据；只检查外层长度，不解析内部结构。"""
    if (
        type(size) is not int
        or not 12 <= size <= MAX_INPUT
        or os.fstat(source.fileno()).st_size != size
    ):
        raise InvalidAudio("invalid source size")
    if media == "audio/wav":
        if source.read(12) != b"RIFF" + (size - 8).to_bytes(4, "little") + b"WAVE":
            raise InvalidAudio("invalid WAV extent")
        return
    if media != "audio/mp4":
        raise InvalidAudio("unsupported media")
    offset = 0
    for _ in range(32):
        source.seek(offset)
        header = source.read(8)
        if len(header) != 8 or (offset == 0 and header[4:] != b"ftyp"):
            break
        length = int.from_bytes(header[:4], "big")
        if length == 0 and header[4:] == b"mdat":
            return
        if length == 1:
            extended = source.read(8)
            length = int.from_bytes(extended, "big")
            if len(extended) != 8 or length < 16:
                break
        if not 8 <= length <= size - offset:
            break
        offset += length
        if offset == size:
            return
    raise InvalidAudio("invalid MP4 extent")


def _aac_samples(info: dict[str, Any], start: int, total: int) -> tuple[int, int]:
    """返回有效采样数和含末包填充的采样数。不能把中间缺帧当作尾差。"""
    packets = info["packets"]
    pts = packets[0]["pts"]
    if (pts, start) not in ((-1024, 0), (0, 0), (0, 2112)):
        raise InvalidAudio("invalid AAC origin")
    skip = start - pts
    # 只核对时钟。即使中间缺了 20 ms，解码也可能成功且总长仍在容差内。
    expected_skip = [{"skip_samples": skip, "discard_padding": 0}] if skip else []
    for i, packet in enumerate(packets):
        if (
            packet["pts"] != pts
            or packet["duration"] != min(1024, total - pts)
            or packet.get("side_data_list", []) != (expected_skip if i == 0 else [])
        ):
            raise InvalidAudio("discontinuous AAC timeline")
        pts += 1024
    if not total <= pts < total + 1024:
        raise InvalidAudio("incomplete AAC timeline")
    if not start:
        return total, pts
    # 由 FFprobe 提取无缝播放标签，不在 Python 中遍历 Apple 的嵌套 box。
    fields = info["format"]["tags"]["iTunSMPB"].split()
    delay, padding, samples = (int(s, 16) for s in fields[1:4])
    if (
        total != pts
        or delay != start
        or not 0 <= padding < 1024
        or samples + delay + padding != total
    ):
        raise InvalidAudio("invalid AAC trim")
    return samples, pts - delay


def _frames(reply: bytes, codec: str, span: timedelta) -> tuple[int, int, int]:
    """期望的解码长度、允许的含填充长度、最终可用于检测的长度。"""
    try:
        info = json.loads(reply)
        (stream,) = info["streams"]
        rate = int(stream["sample_rate"])
        samples = full = stream["duration_ts"]
        if (
            stream["codec_type"] != "audio"
            or stream["codec_name"] != codec
            or stream["channels"] not in (1, 2)
            or not RATE <= rate <= 48000
            or stream["time_base"] != f"1/{rate}"
            or type(samples) is not int
        ):
            raise InvalidAudio("unsupported track")
        if codec == "aac":
            if stream["profile"] != "LC":
                raise InvalidAudio("unsupported AAC profile")
            samples, full = _aac_samples(info, stream["start_pts"], samples)
        if not rate <= samples <= MAX_SECONDS * rate:
            raise InvalidAudio("unsupported duration")
        frames = (samples * RATE + rate - 1) // rate
        full_frames = (full * RATE + rate - 1) // rate
    except InvalidAudio:
        raise
    except ValueError, TypeError, KeyError, IndexError, AttributeError, RecursionError:
        raise InvalidAudio("invalid track") from None

    # 先剔除编码填充，再与采集时长比较。容差不能用来放行缺帧。
    if abs(duration(frames) - span) > timedelta(milliseconds=DURATION_TOLERANCE_MS):
        raise InvalidAudio("capture clock mismatch")
    usable = frames
    if duration(frames) > span:
        usable = (span // timedelta(microseconds=1)) * RATE // 1_000_000
        if usable < RATE:
            raise InvalidAudio("recording too short")
    return frames, full_frames, usable


async def _run(
    tool: Path, args: list[str], source: IO[bytes], sink: IO[bytes], limit: int
) -> int:
    source.seek(0)
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-IBS",
        str(Path(__file__).resolve().with_name("child.py")),
        str(tool),
        *_FLAGS,
        *args,
        stdin=source,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        cwd="/",
        env={},
        close_fds=True,
    )
    try:
        assert proc.stdout is not None
        n = 0
        while block := await proc.stdout.read(65536):
            n += len(block)
            if n > limit:
                raise InvalidAudio("output over budget")
            if sink.write(block) != len(block):
                raise OSError("short scratch write")
        code = await proc.wait()
        if code == LAUNCH_FAILED or code < 0:
            raise RuntimeError("decoder launch failed or terminated")
        if code:
            raise InvalidAudio("decoder rejected input")
        return n
    finally:
        if proc.returncode is None:
            proc.kill()
            # 取消、超时或超量时先排空管道并回收子进程，再释放原件。
            await proc.communicate()


def _readonly(spool: IO[bytes]) -> IO[bytes]:
    # 重新打开匿名文件而不是 dup：子进程不能继承原件的写权限和偏移量。
    spool.flush()
    return open(f"/proc/self/fd/{spool.fileno()}", "rb", buffering=0)


async def decode(
    spool: IO[bytes],
    media: str,
    size: int,
    pcm: IO[bytes],
    span: timedelta,
    *,
    bin_dir: Path = BIN,
    budget: float = 35.0,
) -> int:
    """span 是原件声明的采集时长。成功才可消费已回卷的匿名 PCM 文件。"""
    target = os.fstat(pcm.fileno())
    if (
        not stat.S_ISREG(target.st_mode)
        or target.st_nlink
        or target.st_size
        or pcm.tell()
    ):
        raise ValueError("expected an empty anonymous PCM file")
    with _readonly(spool) as src:
        _check_extent(src, size, media)
        aac = media == "audio/mp4"
        kind, codec = ("mov", "aac") if aac else ("wav", "pcm_s16le")
        # fmt: off
        options = [
            "-threads", "1", "-protocol_whitelist", "fd", "-format_whitelist", kind,
            "-max_streams", "1", "-err_detect", "explode", "-f", kind, "-codec_whitelist", codec,
        ]
        if aac:
            options += ["-enable_drefs", "0", "-use_absolute_path", "0"]
        probe = [*options, "-show_entries", _STREAM + (_AAC if aac else ""), "-of", "json=compact=1", "fd:"]
        convert = [
            "-nostdin", "-xerror", "-filter_threads", "1", *options, "-i", "fd:",
            "-map", "0:a:0", "-ac", "1", "-ar", str(RATE), "-c:a", "pcm_s16le",
            "-threads:a", "1", "-f", "s16le", "pipe:1",
        ]
        # fmt: on
        async with asyncio.timeout(budget):
            with io.BytesIO() as reply:
                await _run(bin_dir / "ffprobe", probe, src, reply, 8 << 20)
                frames, full, usable = _frames(reply.getvalue(), codec, span)
            n = await _run(bin_dir / "ffmpeg", convert, src, pcm, 2 * full)
            if n not in (2 * frames, 2 * full):
                raise InvalidAudio("incomplete PCM")
            pcm.truncate(2 * usable)
            pcm.seek(0)
            return usable
