"""声音处理器自己的布局、配置与完整性检查。只读受审文件，不执行包内程序。"""

import json
import os
import stat
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import cast

if __package__:
    from .audio_decoder import Tools
    from .speech_contract import FIXTURE, MODEL
    from .speech_peer import pin, unique
else:
    from audio_decoder import Tools
    from speech_contract import FIXTURE, MODEL
    from speech_peer import pin, unique

SPEECH_FILES = (
    "tenon_speech.py",
    "speech_peer.py",
    "speech_contract.py",
    "delivery.py",
    "audio_layout.py",
    "audio_container.py",
    "audio_decoder.py",
    "audio_child.py",
)
_FILES = {
    *SPEECH_FILES,
    "tenon_sdk.py",
    "TENON-LICENSE",
    "package.toml",
    "run",
    "peer.json",
    "decoder.json",
}


@dataclass(frozen=True)
class Package:
    name: str
    peer: dict[str, str]
    decoder: dict[str, str]


def profile(peer: dict[str, str]) -> str:
    if peer["model"] not in (MODEL, FIXTURE):
        raise ValueError("invalid model")
    return "语音转写（短录音）" if peer["model"] == MODEL else "测试替身（非识别）"


def _configuration(data: bytes) -> dict[str, str]:
    value = json.loads(data.decode("utf-8"), object_pairs_hook=unique)
    if not isinstance(value, dict) or not all(
        isinstance(v, str) for v in cast(dict[str, object], value).values()
    ):
        raise ValueError("invalid speech configuration")
    return cast(dict[str, str], value)


def inspect_speech(root: Path) -> Package:
    """只读布局和受信入口的身份。整包指纹由 Tenon 审批并校验。"""
    if (
        root.is_symlink()
        or not root.is_dir()
        or {p.name for p in root.iterdir()} != _FILES
    ):
        raise ValueError("unexpected audio package layout")
    config: dict[str, bytes] = {}
    for name in _FILES:
        path = root / name
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not info.st_size:
            raise ValueError("invalid audio package entry")
        if name in ("peer.json", "decoder.json", "package.toml"):
            if info.st_size > 128 * 1024:
                raise ValueError("invalid speech configuration")
            config[name] = path.read_bytes()
    if not os.access(root / "run", os.X_OK):
        raise ValueError("missing executable")
    peer = _configuration(config["peer.json"])
    decoder = _configuration(config["decoder.json"])
    if set(peer) != {"path", "model", "sha256"}:
        raise ValueError("invalid speech peer")
    name = profile(peer)
    doc = tomllib.loads(config["package.toml"].decode())
    if doc != {
        "manifest_version": 1,
        "package": {"namespace": "demo", "id": "speech", "version": "0.5.0"},
        "modules": [
            {
                "id": "main",
                "name": name,
                "version": "0.5.0",
                "protocol": "1.0",
                "command": ["./run"],
                "provides": {"ear.processor": ["2.0"]},
                "requires": [
                    {"service": "ear.task_context", "version": "3.0", "optional": False}
                ],
            }
        ],
    }:
        raise ValueError("manifest and frozen profile disagree")
    if set(decoder) != {"ffmpeg", "ffprobe", "ffmpeg_path", "ffprobe_path"}:
        raise ValueError("invalid decoder configuration")
    if pin(Path(peer["path"]), peer["model"]) != peer:
        raise ValueError("worker identity changed")
    if (
        Tools(Path(decoder["ffmpeg_path"]), Path(decoder["ffprobe_path"])).pin()
        != decoder
    ):
        raise ValueError("decoder identity changed")
    return Package(name, peer, decoder)
