"""用已核实的本机 Linux 构建输入装配一个可搬迁的 Tenon 包，不接受现有实例。"""

import argparse
import hashlib
import shutil
import stat
import tomllib
from pathlib import Path
from tempfile import TemporaryDirectory

from modules.ambient import panns
from tools.build_decoder import verify as verify_binary

ROOT = Path(__file__).resolve().parents[1]
MODULE = Path("modules/ambient")
FILES = (
    "main.py",
    "worker.py",
    "source.py",
    "child.py",
    "decoder.py",
    "pcm.py",
    "processor.py",
    "panns.py",
    "cnn14.py",
    "description.json",
)
# 核对 Ear Core 锁定的 Tenon f219643ad5ac42f9b418a0eafac7bf1f1f4b4157 单文件 SDK。
SDK = {
    "tenon_sdk/__init__.py": (
        "tenon_sdk.py",
        "a4f56fd85e3ab5211b721a35d83d871d12886974be040379628d2d27e09cd950",
    ),
    "LICENSE": (
        "TENON-LICENSE",
        "c71d239df91726fc519c6eb72d318ec65820627232b2f796219e87dcf35d0ab4",
    ),
}


def copy(src: Path, dest: Path) -> None:
    if not stat.S_ISREG(src.lstat().st_mode):
        raise ValueError("only regular package files are allowed")
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dest)
    dest.chmod(0o700 if src.stat().st_mode & 0o111 else 0o600)


def tree(src: Path, dest: Path, exclude: tuple[Path, ...] = ()) -> None:
    if not stat.S_ISDIR(src.lstat().st_mode):
        raise ValueError("invalid package tree")
    for path in src.iterdir():
        if path in exclude or path.name == "__pycache__":
            continue
        target = dest / path.name
        if stat.S_ISDIR(path.lstat().st_mode):
            tree(path, target, exclude)
        else:
            copy(path, target)


def pack(
    output: Path,
    *,
    python: Path,
    packages: Path,
    tenon: Path,
    decoder: Path,
    models: Path,
) -> None:
    if output.exists() or output.is_symlink():
        raise FileExistsError(output)
    for src in (python, packages, tenon, decoder, models):
        if output.resolve().is_relative_to(src.resolve()):
            raise ValueError("output must not be inside a build input")
    with TemporaryDirectory(dir=output.parent) as tmp:
        stage = Path(tmp) / "package"
        for name in ("package.toml", "LICENSE", "NOTICE"):
            copy(ROOT / name, stage / name)
        (module,) = tomllib.loads((stage / "package.toml").read_text())["modules"]
        if module["command"] != [
            "./python/bin/python3.14",
            "-ISB",
            "modules/ambient/main.py",
        ]:
            raise ValueError("unexpected module entry")
        for name in FILES:
            copy(ROOT / MODULE / name, stage / MODULE / name)
        for source, (name, digest) in SDK.items():
            copy(tenon / "sdk/python" / source, stage / name)
            if hashlib.sha256((stage / name).read_bytes()).hexdigest() != digest:
                raise ValueError("unexpected Tenon SDK revision")
        for name in panns.FILES:
            target = stage / MODULE / "models" / name
            copy(models / name, target)
            with target.open("rb") as stream:
                panns.verify(stream, name)
        for name in ("ffmpeg", "ffprobe"):
            target = stage / MODULE / "bin" / name
            copy(decoder / "bin" / name, target)
            verify_binary(target)
        tree(decoder / "share", stage / "decoder-notices")
        # 独立 Python 发行版和专用的 uv --target 目录；不复制开发者的虚拟环境。
        copy(python / "bin/python3.14", stage / "python/bin/python3.14")
        tree(
            python / "lib/python3.14",
            stage / "python/lib/python3.14",
            (python / "lib/python3.14/site-packages",),
        )
        for dep in ("torch", "torchaudio", "numpy"):
            if not (packages / dep / "__init__.py").is_file():
                raise ValueError(f"missing {dep}")
        # 只运行已经编译好的 CPU 算子，不装配 PyTorch 的 C++ 开发头文件。
        tree(
            packages,
            stage / "packages",
            (
                packages / "bin",
                packages / ".lock",
                packages / "distutils-precedence.pth",
                packages / "torch/include",
            ),
        )
        stage.rename(output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    for option in ("python", "packages", "tenon", "decoder", "models"):
        parser.add_argument("--" + option, type=Path, required=True)
    pack(**vars(parser.parse_args()))
