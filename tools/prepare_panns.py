"""仅在构建阶段准备两项固定资源；运行 python -m tools.prepare_panns --help。"""

import argparse
import shutil
import urllib.request
from pathlib import Path
from tempfile import TemporaryDirectory

from modules.ambient.panns import FILES, LABELS, WEIGHTS, verify

URLS = {
    LABELS: "https://storage.googleapis.com/us_audioset/youtube_corpus/v1/csv/class_labels_indices.csv",
    WEIGHTS: "https://zenodo.org/records/3987831/files/Cnn14_DecisionLevelMax_mAP%3D0.385.pth",
}


def prepare(output: Path, sources: Path | None) -> None:
    if output.is_symlink() or output.exists():
        raise FileExistsError(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as tmp:
        stage = Path(tmp) / "models"
        stage.mkdir()
        for name, url in URLS.items():
            target = stage / name
            if sources is None:
                with (
                    urllib.request.urlopen(url, timeout=120) as src,
                    target.open("xb") as dst,
                ):
                    while block := src.read(1 << 20):
                        if dst.tell() + len(block) > FILES[name][0]:
                            raise ValueError(f"oversized asset: {name}")
                        dst.write(block)
            else:
                shutil.copyfile(sources / name, target)
            with target.open("rb") as file:
                verify(file, name)
        stage.rename(output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path, help="新的模型目录")
    parser.add_argument("--sources", type=Path, help="只从此目录复制，不联网")
    args = parser.parse_args()
    prepare(args.output, args.sources)
