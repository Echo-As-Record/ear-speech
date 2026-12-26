"""显式的真实 PANNs CPU 验收。只合成音频，不接受用户录音路径。"""

import argparse
import json
import os
import shutil
from datetime import UTC, datetime, timedelta
from importlib import import_module
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory, TemporaryFile
from unittest.mock import patch

from modules.ambient import panns
from modules.ambient.pcm import RATE
from modules.ambient.processor import STEP, TICK
from tests.audio import encode, tone
from tools.build_decoder import verify as verify_binary


def compare(assets: Path, scratch: Path) -> None:
    """另装上游参考实现时，对比全部有效帧和全部类别，不只比较最高分类。"""
    torch = import_module("torch")
    audio = import_module("torchaudio.functional")
    labels = scratch / "panns_data"
    labels.mkdir()
    # 上游导入时查找此路径，不让它触发下载或使用真正的用户目录。
    with (
        (assets / panns.LABELS).open("rb") as src,
        (labels / panns.LABELS).open("xb") as dst,
    ):
        panns.verify(src, panns.LABELS)
        shutil.copyfileobj(src, dst)
    with patch.dict(os.environ, HOME=str(scratch), MPLBACKEND="Agg"):
        reference = (
            import_module("panns_inference.models")
            .Cnn14_DecisionLevelMax(
                sample_rate=32000,
                window_size=1024,
                hop_size=320,
                mel_bins=64,
                fmin=50,
                fmax=14000,
                classes_num=527,
            )
            .eval()
        )
    with (assets / panns.WEIGHTS).open("rb") as src:
        panns.verify(src, panns.WEIGHTS)
        reference.load_state_dict(
            torch.load(src, map_location="cpu", weights_only=True)["model"]
        )
    config = import_module("panns_inference.config")
    with panns.session(assets) as model, torch.inference_mode():
        assert list(model.labels.items()) == list(
            zip(config.ids, config.labels, strict=True)
        )
        for frames in (1, 3199, RATE, RATE + 37, STEP):
            pcm = (
                Random(42).randbytes(2 * frames)
                if frames == RATE + 37
                else tone(frames)[44:]
            )
            signal = torch.frombuffer(bytearray(pcm), dtype=torch.int16).float() / 32768
            signal = torch.nn.functional.pad(signal, (0, max(0, 5120 - frames)))
            wanted = reference(audio.resample(signal, RATE, 32000)[None, :])[
                "framewise_output"
            ][0]
            actual = torch.tensor(list(model.score(pcm).values())).T
            wanted = wanted[: (frames + TICK - 1) // TICK]
            torch.testing.assert_close(actual, wanted, rtol=1e-5, atol=1e-6)
            print(
                f"参考比对 {frames} 采样点 × 527 类，最大绝对误差 {(actual - wanted).abs().max().item():.3g}"
            )


def run(assets: Path, binaries: Path, encoder: Path, scratch: Path) -> None:
    for name in ("ffmpeg", "ffprobe"):
        verify_binary(binaries / name)
    origin = datetime(2026, 1, 1, tzinfo=UTC)
    spec = json.loads(
        (Path(__file__).parents[1] / "modules/ambient/description.json").read_bytes()
    )
    defaults = {k: v["default"] for k, v in spec["settings"]["properties"].items()}
    silence = tone(2 * RATE)[:44] + bytes(4 * RATE)
    frames = STEP + 3200  # 30 秒完整窗 + 200 ms 短尾
    wave = tone(frames)
    for media, body, length in (
        ("audio/wav", silence, 2 * RATE),
        ("audio/wav", wave, frames),
        ("audio/mp4", encode(encoder, wave), frames),
    ):
        span = timedelta(seconds=length / RATE)
        with TemporaryFile(dir=scratch) as source:
            source.write(body)
            rows = panns.analyze(
                source,
                media,
                len(body),
                origin,
                span,
                defaults,
                scratch=scratch,
                assets=assets,
                bin_dir=binaries,
            )
        if body == silence:
            assert not rows, "unexpected event on synthetic silence"
        else:
            assert any(
                r["data"]["class_id"] == "/m/01v_m0"
                and r["data"]["label"] == "Sine wave"
                for r in rows
            ), "expected a tone event from the fixed checkpoint"
        for row in rows:
            start, end = (
                datetime.fromisoformat(row[k]) for k in ("started_at", "ended_at")
            )
            assert origin <= start < end <= origin + span
            assert end - start >= timedelta(milliseconds=200)
            assert (start - origin) // timedelta(seconds=30) == (
                end - origin - timedelta(microseconds=1)
            ) // timedelta(seconds=30)
            assert row["data"]["model_version"] == panns.VERSION
            assert row["format"] == "ear_audio.ambient.v1"
            assert 0.5 <= row["data"]["score"] <= 1
        print(
            media, span, len(rows), "条候选", sorted({r["data"]["label"] for r in rows})
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--assets", required=True, type=Path)
    parser.add_argument("--decoder-bin", required=True, type=Path)
    parser.add_argument("--encoder", required=True, type=Path)
    parser.add_argument("--reference", action="store_true", help="另与上游实现比对")
    args = parser.parse_args()
    if not __debug__ or os.getuid() == 0:
        parser.error("需要非 root 账号，不能关闭断言")
    with TemporaryDirectory(dir="/var/tmp", prefix="ear-panns-check-") as tmp:
        if args.reference:
            compare(args.assets, Path(tmp))
        run(
            args.assets,
            args.decoder_bin.resolve(strict=True),
            args.encoder.resolve(strict=True),
            Path(tmp),
        )
