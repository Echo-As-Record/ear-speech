"""只用于测试的有界协议替身，不加载模型、设备或真实音频。"""

import json
import secrets
import sys
from pathlib import Path

from build_package import build
from delivery import STAMP
from speech_contract import FIXTURE, RESIDENT


def fixture_peer(folder: Path, *, resident: bool = False) -> Path:
    peer = folder / "synthetic-only"
    peer.write_text(
        f"""#!{sys.executable} -IS
import json,os,sys,time
from pathlib import Path
base=Path({str(folder)!r})
def event(kind):
    with (base/'events').open('a') as log:print(kind,os.getpid(),file=log)
resident={resident!r}
event('boot')
if (base/'bad-start').exists():sys.exit(2)
print(json.dumps(dict(ready=True,model={FIXTURE!r},protocol={RESIDENT!r} if resident else None)),flush=True)
for line in sys.stdin.buffer:
    msg=json.loads(line)
    if 'finish' in msg:
        assert resident and set(msg)==set(('finish','count','seal'))
        event('release')
        print(json.dumps(dict(released=msg['finish'],seal='bad' if (base/'bad-ack').exists() else msg['seal'])),flush=True)
        continue
    assert set(msg)==(set(('batch','index','frames')) if resident else set(('index','frames')))
    i=msg['index'];n=msg['frames']
    if len(sys.stdin.buffer.read(n*2))!=n*2:raise ValueError
    event('window')
    if (base/'slow').exists():time.sleep(32)
    if (base/'pause').exists() and not (base/'resume').exists():
        (base/'pid').write_text(str(os.getpid()))
        time.sleep(90)
    partial=i==1 and (base/'partial').exists()
    result=dict(index=i,status='partial' if partial else 'complete',segments=[] if partial else [dict(first_frame=1600,after_frame=n-1600,speaker='S01',text='合成协议测试，不是语音识别结果。')])
    if resident:result['batch']='old' if (base/'stale').exists() else msg['batch']
    print(json.dumps(result),flush=True)
""",
        encoding="utf-8",
    )
    peer.chmod(0o700)
    return peer


def boots(folder: Path) -> list[str]:
    return [
        line.split()[1]
        for line in (folder / "events").read_text().splitlines()
        if line.startswith("boot ")
    ]


def speech_package(root: Path, name: str, *, resident: bool) -> Path:
    for tool in ("ffmpeg", "ffprobe"):
        binary = root / tool
        binary.write_text(
            "#!/bin/sh\necho 'Supported file protocols: Input: fd pipe Output: fd pipe'\n"
        )
        binary.chmod(0o700)
    target = root / name
    digest = build(
        target,
        root,
        fixture_peer(root, resident=resident),
        resident=resident,
        fixture=True,
    )
    (target / STAMP).write_text(
        json.dumps({"fingerprint": digest, "proof": secrets.token_hex(32)})
    )
    return target
