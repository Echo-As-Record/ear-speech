"""解码与事件检测共用的采样时钟和输入上限。"""

from datetime import UTC, datetime, timedelta

RATE = 16_000
MAX_SECONDS = 31 * 60
MAX_INPUT = 128 * 1024 * 1024


def duration(frames: int) -> timedelta:
    # 一帧 62.5 微秒。从原点换算每个边界，半微秒取最近偶数，不累加舍入误差。
    return timedelta(microseconds=round(frames * 62.5))


def instant(value: datetime) -> str:
    return (
        value.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")
    )
