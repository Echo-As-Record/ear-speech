"""受限解码器的离线回归；只合成音频，不启动服务或写入记录。"""

import argparse
import asyncio
import io
import os
import subprocess
import wave
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile

from modules.ambient.decoder import InvalidAudio, decode
from modules.ambient.pcm import RATE
from modules.ambient.processor import Model, process
from tools.build_decoder import verify as verify_binary


def tone(frames: int, rate: int = RATE, channels: int = 1) -> bytes:
    output = io.BytesIO()
    with wave.open(output, "wb") as wav:
        wav.setparams((channels, 2, rate, 0, "NONE", "not compressed"))
        first = b"\x00\x04" * channels * 20 + b"\x00\xfc" * channels * 20
        wav.writeframes((first * (frames // 40 + 1))[: 2 * frames * channels])
    return output.getvalue()


def encode(encoder: Path, body: bytes, *, tracks: int = 1, gap: bool = False) -> bytes:
    # 独立合成目录，不向编码器暴露数据库、宿主目录或实际采集文件。
    with TemporaryDirectory(dir="/var/tmp", prefix="ear-tone-") as folder:
        out = Path(folder) / "tone.m4a"
        subprocess.run(
            [
                encoder,
                "-v",
                "error",
                "-nostdin",
                "-f",
                "wav",
                "-i",
                "pipe:0",
                *(["-map", "0:a:0"] * tracks),
                *(["-af", r"asetpts=PTS+gte(T\,1)*320"] if gap else []),
                "-c:a",
                "aac",
                "-b:a",
                "32k",
                "-f",
                "ipod",
                out,
            ],
            input=body,
            check=True,
            timeout=60,
        )
        return out.read_bytes()


async def direct(
    bin_dir: Path, folder: Path, body: bytes, media: str, frames: int
) -> None:
    sizes: list[int] = []

    def score(window: bytes) -> dict[str, list[float]]:
        assert any(window)
        if media == "audio/wav" and len(body) == 44 + frames * 2:
            start = 44 + 2 * sum(sizes)
            assert window == body[start : start + len(window)]
        sizes.append(len(window) // 2)
        return {"/m/06mb1": [0.7] * ((len(window) + 319) // 320)}

    origin = datetime(2026, 1, 1, tzinfo=UTC)
    settings = {"threshold": 0.5, "minimum_duration_ms": 200, "category_filter": "all"}
    model = Model("synthetic-protocol-only", {"/m/06mb1": "Rain"}, score)
    with TemporaryFile(dir=folder) as source, TemporaryFile(dir=folder) as pcm:
        source.write(body)
        count = await decode(
            source,
            media,
            len(body),
            pcm,
            timedelta(seconds=frames / RATE),
            bin_dir=bin_dir,
        )
        assert count == frames
        rows = process(pcm, count, origin, settings, nullcontext(model))
    windows, tail = divmod(frames, 480000)
    assert sizes == [480000] * windows + ([tail] if tail else [])
    assert len(rows) == windows + int(tail >= 3200)
    end = frames if tail >= 3200 else windows * 480000
    assert datetime.fromisoformat(rows[-1]["ended_at"]) == origin + timedelta(
        seconds=end / RATE
    )


async def verify(bin_dir: Path, encoder: Path, quick: bool = False) -> None:
    for binary in ("ffmpeg", "ffprobe"):
        verify_binary(bin_dir / binary)
    with TemporaryDirectory(prefix="ear-decode-", dir="/var/tmp") as tmp:
        root = Path(tmp)
        frames = 964000
        wav = tone(frames)
        aac = encode(encoder, wav)
        multi = encode(encoder, wav, tracks=2)
        stereo = tone(44100 * 60 + 11025, 44100, 2)
        for pcm, compressed in ((wav, aac), (stereo, encode(encoder, stereo))):
            await direct(bin_dir, root, pcm, "audio/wav", frames)
            await direct(bin_dir, root, compressed, "audio/mp4", frames)
        # 199 ms 的尾窗编码后解码为 208 ms；填充不能让它满足 200 ms 门槛。
        for ms in (30199, 30200):
            await direct(
                bin_dir, root, encode(encoder, tone(ms * 16)), "audio/mp4", ms * 16
            )
        for rejected, media, span in (
            (multi, "audio/mp4", frames),
            (aac[:-20], "audio/mp4", frames),
            (b"no mp4", "audio/mp4", frames),
            (aac, "audio/wav", frames),
            (wav[:-1], "audio/wav", frames),
            (wav + b"x", "audio/wav", frames),
            (tone(RATE * 2, channels=3), "audio/wav", RATE * 2),
            (tone(16000, 8000), "audio/wav", RATE * 2),
            (encode(encoder, tone(32400), gap=True), "audio/mp4", 32400),
        ):
            try:
                await direct(bin_dir, root, rejected, media, span)
            except InvalidAudio:
                pass
            else:
                raise AssertionError("malformed input accepted")
        print(
            "真实解码：16 kHz 单声道和 44.1 kHz 双声道 WAV、AAC 均归一到 16 kHz PCM16。",
            flush=True,
        )
        if not quick:
            long_audio = encode(encoder, tone(1800 * RATE))
            await direct(bin_dir, root, long_audio, "audio/mp4", 1800 * RATE)
            print("30 分钟合成 AAC → 28,800,000 帧，60 个连续窗口。", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="仅受信工具和合成音频，不启动服务")
    parser.add_argument("--decoder-bin", required=True, type=Path)
    parser.add_argument("--encoder", required=True, type=Path)
    parser.add_argument("--quick", action="store_true", help="跳过 30 分钟合成 AAC")
    args = parser.parse_args()
    if not __debug__ or os.getuid() == 0:
        parser.error("需要非 root 账号，不能关闭断言")
    asyncio.run(
        verify(
            args.decoder_bin.resolve(strict=True),
            args.encoder.resolve(strict=True),
            args.quick,
        )
    )
