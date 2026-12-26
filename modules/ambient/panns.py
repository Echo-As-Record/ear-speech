"""PANNs Cnn14_DecisionLevelMax 的本地 CPU 适配器。运行时不下载任何资源。"""

import asyncio
import csv
import hashlib
import io
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import contextmanager
from datetime import datetime, timedelta
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryFile
from typing import IO, Any

from .cnn14 import framewise
from .decoder import BIN, decode
from .pcm import RATE
from .processor import STEP, TICK, Model, process

ASSETS = Path(__file__).resolve().parent / "models"
WEIGHTS = "panns.pth"
LABELS = "class_labels_indices.csv"
FILES = {
    WEIGHTS: (
        327428481,
        "dd3b4043a87d4ec13df8082c0fcfee3fb5084151808e47e060987a95eabdd142",
    ),
    LABELS: (14675, "cdd1049833c4b86127c2773ac0d14a2754b6a6d0d1798002ed5c66e699708429"),
}
VERSION = "panns-decisionmax-dd3b4043-cpu-fp32-ambient-v1"
CLASSES = 527


def verify(stream: io.BufferedReader, name: str) -> None:
    size, digest = FILES[name]
    if stream.seek(0, 2) != size:
        raise ValueError(f"incorrect asset size: {name}")
    stream.seek(0)
    if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
        raise ValueError(f"incorrect asset digest: {name}")
    stream.seek(0)


def labels_from_csv(data: bytes) -> dict[str, str]:
    rows = csv.reader(io.StringIO(data.decode("utf-8"), newline=""), strict=True)
    if next(rows, None) != ["index", "mid", "display_name"]:
        raise ValueError("invalid AudioSet header")
    labels: dict[str, str] = {}
    for index, mid, label in rows:
        if index != str(len(labels)) or mid in labels or not mid or not label.strip():
            raise ValueError("invalid AudioSet class order")
        labels[mid] = label
    if len(labels) != CLASSES:
        raise ValueError("incomplete AudioSet labels")
    return labels


def _load(stream: IO[bytes]) -> Callable[[bytes], Any]:
    """只在确认本地资源完整之后引入可选推理依赖。"""
    torch = import_module("torch")
    resample = import_module("torchaudio.functional").resample
    weights = torch.load(stream, map_location="cpu", weights_only=True)["model"]

    def infer(pcm: bytes) -> Any:
        with torch.inference_mode():
            signal = torch.frombuffer(bytearray(pcm), dtype=torch.int16).float() / 32768
            waveform = resample(signal, RATE, 32000)
            return framewise(torch, weights, waveform)

    return infer


@contextmanager
def session(assets: Path = ASSETS) -> Generator[Model]:
    """一份录音加载一次，窗口间只复用权重，不保留音频或检测状态。"""
    with (assets / LABELS).open("rb") as file:
        verify(file, LABELS)
        labels = labels_from_csv(file.read())
    with (assets / WEIGHTS).open("rb") as file:
        verify(file, WEIGHTS)
        infer = _load(file)

    def score(pcm: bytes) -> Mapping[str, Sequence[float]]:
        if infer is None:
            raise RuntimeError("closed PANNs session")
        samples, extra = divmod(len(pcm), 2)
        if extra or not 0 < samples <= STEP:
            raise ValueError("invalid PCM window")
        # 5 次二倍池化至少需要 32 个时间步。补零只供本窗计算，不计入事件时长。
        padded = max(samples, 32 * TICK)
        matrix = infer(pcm.ljust(2 * padded, b"\0"))
        if matrix.shape != (padded // TICK + 1, CLASSES):
            raise ValueError("invalid PANNs frame grid")
        # 居中 STFT 在整 10 ms 边界会多给一帧；非整帧则保留最后一帧。
        ticks = (samples + TICK - 1) // TICK
        columns = matrix[:ticks].transpose(0, 1).tolist()
        return dict(zip(labels, columns, strict=True))

    try:
        yield Model(VERSION, labels, score)
    finally:
        infer = None


def analyze(
    source: IO[bytes],
    media: str,
    size: int,
    started_at: datetime,
    span: timedelta,
    settings: Mapping[str, object],
    *,
    scratch: Path,
    assets: Path = ASSETS,
    bin_dir: Path = BIN,
) -> list[dict[str, Any]]:
    """单份录音的同步计算入口，供独立工作进程调用，不在宿主 RPC 事件循环中执行。"""
    with TemporaryFile(dir=scratch) as pcm:
        frames = asyncio.run(decode(source, media, size, pcm, span, bin_dir=bin_dir))
        return process(pcm, frames, started_at, settings, session(assets))
