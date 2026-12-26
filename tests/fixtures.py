"""只用于测试的有界协议替身，不加载模型、设备或真实音频。"""

import sys
from pathlib import Path

from build_package import build
from speech_contract import FIXTURE


def fixture_peer(folder: Path) -> Path:
    peer = folder / "synthetic-only"
    peer.write_text(
        f"""#!{sys.executable} -IS
import json,os,sys,time
from pathlib import Path
base=Path({str(folder)!r})
def event(kind):
    with (base/'events').open('a') as log:print(kind,os.getpid(),file=log)
event('boot')
if (base/'bad-start').exists():sys.exit(2)
if (base/'slow-start').exists():time.sleep(90)
print(json.dumps(dict(ready=True,model='other' if (base/'wrong-model').exists() else {FIXTURE!r})),flush=True)
for line in sys.stdin.buffer:
    msg=json.loads(line)
    assert set(msg)==set(('index','frames'))
    i=msg['index'];n=msg['frames']
    if len(sys.stdin.buffer.read(n*2))!=n*2:raise ValueError
    event('window')
    if (base/'slow').exists():time.sleep(32)
    if (base/'pause').exists() and not (base/'resume').exists():
        (base/'pid').write_text(str(os.getpid()))
        until=time.monotonic()+45
        while not (base/'resume').exists():
            if time.monotonic()>until:sys.exit(3)
            time.sleep(.02)
    partial=i==1 and (base/'partial').exists()
    result=dict(index=i,status='partial' if partial else 'complete',segments=[] if partial else [dict(first_frame=1600,after_frame=n-1600,speaker='S01',text='合成协议测试，不是语音识别结果。')])
    print(json.dumps(result),flush=True)
if (base/'slow-exit').exists():time.sleep(90)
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


def speech_package(root: Path, name: str) -> Path:
    for tool in ("ffmpeg", "ffprobe"):
        binary = root / tool
        binary.write_text(
            "#!/bin/sh\necho 'Supported file protocols: Input: fd pipe Output: fd pipe'\n"
        )
        binary.chmod(0o700)
    target = root / name
    build(target, root, fixture_peer(root), fixture=True)
    return target
