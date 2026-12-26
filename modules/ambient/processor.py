"""从一份已解码的 PCM16 录音生成环境音候选，不负责宿主通信和发布。"""

import json
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import IO, Any

from audio_layout import MAX_SECONDS, RATE, STEP, duration, instant

TICK = RATE // 100  # 每个分数覆盖 10 ms，最后一个可能不足 10 ms。
SPEECH = "/m/09x0r"
MAX_RECORDS = 4096
MAX_BYTES = 8 << 20


@dataclass(frozen=True)
class Settings:
    threshold: float
    minimum_duration_ms: int
    category_filter: str

    @classmethod
    def parse(cls, snapshot: Mapping[str, object]) -> Settings:
        """Core 交付完整快照；不能把损坏或缺失的设置当成默认值。"""
        if set(snapshot) != {"threshold", "minimum_duration_ms", "category_filter"}:
            raise ValueError("invalid ambient settings")
        threshold = snapshot["threshold"]
        minimum = snapshot["minimum_duration_ms"]
        category = snapshot["category_filter"]
        if (
            (type(threshold) is not int and type(threshold) is not float)
            or not 0 <= threshold <= 1
            or type(minimum) is not int
            or not 10 <= minimum <= 30000
            or not isinstance(category, str)
            or category not in ("all", "exclude_speech")
        ):
            raise ValueError("invalid ambient settings")
        return cls(threshold, minimum, category)


@dataclass(frozen=True)
class Model:
    """本次加载的模型。适配器固定类别表，按 ID 返回各类的有效帧分数。"""

    version: str
    labels: Mapping[str, str]
    score: Callable[[bytes], Mapping[str, Sequence[float]]]


def _runs(
    scores: Sequence[float], frames: int, settings: Settings
) -> Iterator[tuple[int, int, float]]:
    """只在本窗内合并。先按真实采样点裁尾，再判断连续时长。"""
    ticks = (frames + TICK - 1) // TICK
    if len(scores) != ticks:
        raise ValueError("incomplete ambient scores")
    minimum = settings.minimum_duration_ms * (RATE // 1000)
    first: int | None = None
    peak = 0.0
    for i, score in enumerate(scores):
        if type(score) not in (int, float) or not 0 <= score <= 1:
            raise ValueError("invalid ambient score")
        if score >= settings.threshold:
            if first is None:
                first = i * TICK
            peak = max(peak, score)
        elif first is not None:
            if i * TICK - first >= minimum:
                yield first, i * TICK, peak
            first, peak = None, 0.0
    if first is not None and frames - first >= minimum:
        yield first, frames, peak


def _events(
    model: Model,
    labels: Mapping[str, str],
    window: bytes,
    offset: int,
    origin: datetime,
    settings: Settings,
) -> Iterator[dict[str, Any]]:
    count = len(window) // 2
    scores = model.score(window)
    if scores.keys() != labels.keys():
        raise ValueError("ambient class mismatch")
    for key, values in scores.items():
        for first, after, peak in _runs(values, count, settings):
            if key == SPEECH and settings.category_filter == "exclude_speech":
                continue
            yield {
                "type": "ambient",
                "format": "ear_audio.ambient.v1",
                "evidence": "inferred",
                "started_at": instant(origin + duration(offset + first)),
                "ended_at": instant(origin + duration(offset + after)),
                "data": {
                    "label": labels[key],
                    "class_id": key,
                    "taxonomy": "audioset-527",
                    "score": peak,
                    "model_version": model.version,
                },
            }


def process(
    pcm: IO[bytes],
    frames: int,
    started_at: datetime,
    snapshot: Mapping[str, object],
    session: AbstractContextManager[Model],
) -> list[dict[str, Any]]:
    """按 16 kHz 单声道时钟读取。验证全部窗口、EOF 和模型退出后才返回。"""
    settings = Settings.parse(snapshot)
    if type(frames) is not int or not RATE <= frames <= MAX_SECONDS * RATE:
        raise ValueError("invalid PCM duration")
    if started_at.utcoffset() is None:
        raise ValueError("missing capture timezone")
    origin = started_at.astimezone(UTC)
    records: list[dict[str, Any]] = []
    size = 0
    with session as model:
        labels = dict(model.labels)
        if (
            not model.version.strip()
            or len(model.version) > 128
            or not labels
            or any(
                not key.strip() or len(key) > 128 or not name.strip() or len(name) > 256
                for key, name in labels.items()
            )
        ):
            raise ValueError("invalid ambient model metadata")
        # 旧转写的 ranges 会移动不足一秒的尾窗，不能沿用其计算边界。
        for offset in range(0, frames, STEP):
            count = min(STEP, frames - offset)
            window = pcm.read(2 * count)
            if len(window) != 2 * count:
                raise ValueError("incomplete PCM")
            for record in _events(model, labels, window, offset, origin, settings):
                size += len(
                    json.dumps(
                        record, ensure_ascii=False, separators=(",", ":")
                    ).encode()
                )
                if len(records) >= MAX_RECORDS or size > MAX_BYTES:
                    raise ValueError("ambient result limit exceeded")
                records.append(record)
        if pcm.read(1):
            raise ValueError("unexpected PCM suffix")
        records.sort(key=lambda r: (r["started_at"], r["data"]["class_id"]))
        return records
    # 上下文即使吞掉内部异常，也不能把已生成的前缀作为完整结果返回。
    raise RuntimeError("ambient session suppressed a failure")
