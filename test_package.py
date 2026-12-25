"""可在只有声音源码和锁定 SDK 的目录执行；所有工具均为合成替身。"""

import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

if __package__:
    from .build_package import build
    from .delivery import inspect_speech
else:
    from build_package import build
    from delivery import inspect_speech


class StandaloneTests(TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(TemporaryDirectory()))
        for name in ("ffmpeg", "ffprobe", "worker"):
            path = self.root / name
            path.write_text(
                "#!/bin/sh\necho 'Supported file protocols: Input: fd pipe Output: fd pipe'\n"
                if name != "worker"
                else "#!/bin/sh\nexit 77\n"
            )
            path.chmod(0o700)
        self.worker = self.root / "worker"
        self.package = self.root / "speech"

    def test_independent_fixture_and_model_packages(self) -> None:
        for flag, title in (
            (True, "测试替身（非识别）"),
            (False, "语音转写（短录音）"),
        ):
            dest = self.root / str(flag)
            self.assertEqual(build(dest, self.root, self.worker, fixture=flag), title)
            checked = inspect_speech(dest)
            self.assertEqual(checked.name, title)
            self.assertEqual(set(checked.peer), {"path", "model", "sha256"})
            self.assertEqual(
                {p.name for p in dest.glob("*.json")}, {"peer.json", "decoder.json"}
            )
            self.assertFalse((dest / "tenon_rpc.py").exists())
            self.assertTrue((dest / "TENON-LICENSE").is_file())
            subprocess.run(
                [
                    sys.executable,
                    "-BES",
                    "-c",
                    "import tenon_speech;from pathlib import Path;import tenon_sdk;assert Path(tenon_sdk.__file__).parent==Path.cwd()",
                ],
                cwd=dest,
                check=True,
                timeout=10,
            )

    def test_mismatched_mode_or_model_is_rejected_without_execution(self) -> None:
        build(self.package, self.root, self.worker, fixture=True)
        path = self.package / "peer.json"
        original = json.loads(path.read_bytes())
        for change in (
            {"mode": "unknown"},
            {"model": "unknown"},
            {"sha256": "0" * 64},
        ):
            path.write_text(json.dumps(original | change))
            with self.assertRaises(ValueError):
                inspect_speech(self.package)
        path.write_text(json.dumps(original))
        for external in (self.worker, self.root / "ffmpeg", self.root / "ffprobe"):
            data = external.read_bytes()
            external.write_bytes(data + b"# changed\n")
            with self.assertRaises(ValueError):
                inspect_speech(self.package)
            external.write_bytes(data)

    def test_changed_manifest_or_extra_file_is_rejected(self) -> None:
        build(self.package, self.root, self.worker, fixture=True)
        manifest = self.package / "package.toml"
        original = manifest.read_text()
        for changed in (
            original.replace('"ear.processor"', '"other.service"'),
            original.replace("optional = false", "optional = true"),
        ):
            manifest.write_text(changed)
            with self.assertRaisesRegex(ValueError, "manifest"):
                inspect_speech(self.package)
        manifest.write_text(original)
        (self.package / "extra.json").write_text("{}")
        with self.assertRaisesRegex(ValueError, "layout"):
            inspect_speech(self.package)
