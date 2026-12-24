"""可选端到端验收。只接收可信工具路径，始终创建临时实例和合成账号。"""

import argparse
import hashlib
import http.client
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Callable, Generator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from tenon_sdk import Frame

from speech_contract import FIXTURE
from tests.audio import tone
from tests.fixtures import boots, fixture_peer

ROOT = Path(__file__).resolve().parents[1]
API = "/api/dev0-1"
CORE = "ear.core.main"
MODULE = "demo.speech.main"


def run(*args: str | Path, cwd: Path | None = None, timeout: int = 45) -> str:
    return subprocess.check_output(args, cwd=cwd, timeout=timeout, text=True).strip()


def until(probe: Callable[[], Any], timeout: float = 20) -> Any:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if result := probe():
            return result
        time.sleep(0.1)
    raise TimeoutError("等待合成验收条件超时")


@contextmanager
def database(root: Path) -> Generator[str]:
    # 私有父目录；只挂载空的套接字子目录，不映射网络端口、不接受外部 DSN。
    folder = root / "pg"
    folder.mkdir()
    folder.chmod(0o777)
    container = run(
        "docker",
        "run",
        "--rm",
        "-d",
        "--network=none",
        "--mount",
        f"type=bind,src={folder},dst=/test",
        "-e",
        "POSTGRES_HOST_AUTH_METHOD=trust",
        "-e",
        "POSTGRES_DB=package_test",
        "postgres:17-alpine",
        "-c",
        "listen_addresses=",
        "-c",
        "unix_socket_directories=/var/run/postgresql,/test",
        "-c",
        "cluster_name=template_test",
    )
    try:

        def ready():
            # 初始化阶段还会运行临时数据库，等容器的 PID 1 切到正式进程。
            processes = run("docker", "top", container, "-eo", "pid,comm").splitlines()
            if (
                len(processes) < 2
                or processes[1].split()[-1] != "postgres"
                or not (folder / ".s.PGSQL.5432").is_socket()
            ):
                return False
            probe = subprocess.run(
                [
                    "docker",
                    "exec",
                    container,
                    "psql",
                    "-h",
                    "/test",
                    "-U",
                    "postgres",
                    "-d",
                    "package_test",
                    "-Atc",
                    "SHOW cluster_name",
                ],
                capture_output=True,
                text=True,
                check=False,
                timeout=5,
            )
            return probe.returncode == 0 and probe.stdout.strip() == "template_test"

        until(ready, timeout=45)
        yield f"dbname=package_test host={folder} port=5432 user=postgres"
    finally:
        stopped = subprocess.run(
            ["docker", "stop", container], capture_output=True, timeout=30, check=False
        )
        if stopped.returncode and sys.exception() is None:
            raise RuntimeError("临时容器未能正常停止，请核对：" + container)


class Client:
    def __init__(self, port: int):
        self.port = port
        self.headers: dict[str, str] = {}

    def request(
        self,
        method: str,
        path: str,
        body: Frame | bytes | None = None,
        status: int = 200,
        mime: str = "application/json",
    ) -> Frame:
        if isinstance(body, dict):
            body = json.dumps(body).encode()
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=6)
        try:
            conn.request(method, path, body, self.headers | {"Content-Type": mime})
            reply = conn.getresponse()
            data = reply.read()
            if reply.status != status:
                raise RuntimeError(
                    f"{method} {path}: HTTP {reply.status}，预期 {status}"
                )
            return json.loads(data)
        finally:
            conn.close()

    def login(self, name: str) -> None:
        account = {"username": name, "password": secrets.token_hex(16)}
        self.request("POST", API + "/auth/register", account, 201)
        session = self.request(
            "POST", API + "/auth/login", account | {"device_id": str(uuid.uuid7())}
        )
        self.headers = {"Authorization": "Bearer " + session["access_token"]}

    def upload(self, data: bytes, span_us: int | None) -> str:
        raw = str(uuid.uuid7())
        origin = datetime(2026, 12, 23, 23, 59, 45, 123456, tzinfo=UTC)
        meta = {
            "id": raw,
            "type": "audio",
            "format": None,
            "media_type": "audio/wav",
            "file_name": "sample.wav",
            "capture_device_id": str(uuid.uuid7()),
            "source_type": "phone",
            "source_id": str(uuid.uuid7()),
            "started_at": origin.isoformat(),
            "ended_at": None
            if span_us is None
            else (origin + timedelta(microseconds=span_us)).isoformat(),
            "timezone": None,
            "capture_note": None,
            "file_size_bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
        }
        boundary = secrets.token_hex(16)
        body = (
            (
                f'--{boundary}\r\nContent-Disposition: form-data; name="metadata"\r\n\r\n{json.dumps(meta)}\r\n'
                f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="sample.wav"\r\nContent-Type: audio/wav\r\n\r\n'
            ).encode()
            + data
            + f"\r\n--{boundary}--\r\n".encode()
        )
        for status in (201, 200):
            receipt = self.request(
                "PUT",
                f"{API}/raw-data/{raw}",
                body,
                status,
                "multipart/form-data; boundary=" + boundary,
            )
            assert receipt["sha256"] == meta["sha256"]
        return f"{API}/raw-data/{raw}/processing/{MODULE}"

    def entry(self) -> Frame:
        return next(
            m
            for m in self.request("GET", API + "/modules")["modules"]
            if m["id"] == MODULE
        )

    def enable(self, on: bool) -> None:
        entry = self.entry()
        payload: Frame = {
            "base_policy_revision": entry["policy_revision"],
            "enabled": on,
            "granted_permissions": [],
            "granted_scope_ids": [],
        }
        self.request("PUT", f"{API}/modules/{entry['installation_id']}/access", payload)

    def wait(self, path: str, state: str, budget: float = 15) -> Frame:
        def poll() -> Frame | None:
            task = self.request("GET", path)["latest"]
            if (
                task
                and task["status"] in ("succeeded", "failed", "cancelled")
                and task["status"] != state
            ):
                raise RuntimeError(
                    f"unexpected task state: {task['status']} ({task['failure']})"
                )
            return task if task and task["status"] == state else None

        return until(poll, budget)

    def rows(self, batch: Frame) -> list[Frame]:
        return self.request("GET", API + "/records?processing_id=" + batch["id"])[
            "items"
        ]


def exercise(
    root: Path, c: Client, beta: Client, resident: bool, quick: bool
) -> tuple[str, Frame, list[Frame]]:
    c.login("alpha")
    beta.login("beta")
    until(lambda: c.entry()["availability"] == "available")
    assert not c.entry()["enabled"] and not beta.entry()["enabled"]
    before = c.upload(tone(16000), 1000000)
    c.enable(True)
    assert c.request("GET", before) == {"latest": None}
    cross = not resident and not quick
    if cross:
        (root / "slow").touch()
    started = time.monotonic()
    payload = tone(38 * 16000)
    path = c.upload(payload, 38000000)
    done = c.wait(path, "succeeded", 200)
    if cross:
        assert time.monotonic() - started > 60
        remove_marker(root, "slow")
    rows = c.rows(done)
    assert done["attempts"] == 1 and len(rows) == done["result_count"] == 2
    assert {x["data"]["window"] for x in rows} == {0, 1}
    for x in rows:
        assert (
            x["raw_data_id"] == done["raw_data_id"]
            and x["producer"] == MODULE
            and x["producer_version"] == "0.3.0"
        )
        assert (
            x["type"] == "speech"
            and x["evidence"] == "inferred"
            and x["data"]["model"] == FIXTURE
        )
        assert x["content"] == x["data"]["text"] and x["format"] == "demo.speech.v1"
    beta.request("GET", path, status=404)
    assert not beta.rows(done)
    print(
        "两窗一批，首次授权、重传去重与跨账号隔离通过。",
        "已跨 60 秒初始租期。" if cross else "",
        flush=True,
    )
    if resident:

        def submit(client: Client) -> str:
            item = client.wait(client.upload(tone(32000), 2000000), "succeeded")
            assert item["result_count"] == item["attempts"] == 1
            assert not (c if client is beta else beta).rows(item)
            return boots(root)[-1]

        (first,) = boots(root)
        assert submit(c) == first and len(boots(root)) == 1
        c.enable(False)
        c.enable(True)
        second = submit(c)
        assert second != first and not (Path("/proc") / first).exists()
        beta.enable(True)
        third = submit(beta)
        assert third != second and not (Path("/proc") / second).exists()
        assert submit(beta) == third and len(boots(root)) == 3
        assert (
            submit(c) != third
            and len(boots(root)) == 4
            and not (Path("/proc") / third).exists()
        )
        print("短驻留：6 批 4 次启动，换账号或授权前回收旧进程。", flush=True)
    (root / "partial").touch()
    retry = c.upload(payload, 38000000)
    failed = c.wait(retry, "failed")
    assert failed["result_count"] is None and not c.rows(failed)
    remove_marker(root, "partial")
    req = {
        "request_id": str(uuid.uuid7()),
        "policy_revision": c.entry()["policy_revision"],
        "retry_processing_id": failed["id"],
    }
    c.request("POST", retry, req)
    retried = c.wait(retry, "succeeded")
    assert (
        retried["id"] == failed["id"]
        and retried["attempts"] == 2
        and len(c.rows(retried)) == 2
    )
    assert c.request("POST", retry, req) == retried
    original = c.rows(retried)[0]
    url = f"{API}/records/{original['id']}?base_revision={original['revision']}"
    correction = {"data": original["data"] | {"text": "用户修订的合成样例。"}}
    edited = c.request("PATCH", url, correction)
    assert (
        edited["content"] == correction["data"]["text"]
        and edited["evidence"] == "user_stated"
    )
    assert edited["producer"] == MODULE and edited["processing_id"] == retried["id"]
    c.request("PATCH", url, correction, status=409)
    silent = tone(16000)[:44] + bytes(32000)
    blank = c.wait(c.upload(silent, 1000000), "succeeded")
    assert blank["result_count"] == 0 and not c.rows(blank)
    for data, span, reason in (
        (tone(61 * 16000), 61000000, "input-too-large"),
        (silent[:-1], 1000000, "invalid-input"),
        (silent, 2000000, "invalid-input"),
        (silent, None, "invalid-input"),
    ):
        bad = c.wait(c.upload(data, span), "failed")
        assert bad["failure"] == reason and not c.rows(bad)
    if resident:
        c.wait(c.upload(tone(32000), 2000000), "succeeded")
    warm = boots(root)[-1]
    (root / "pause").touch()
    active = c.upload(tone(32000), 2000000)
    pid = root / "pid"
    until(lambda: pid.is_file() and pid.stat().st_size)
    child = Path("/proc") / pid.read_text()
    assert child.exists() and (not resident or child.name == warm)
    c.enable(False)
    cancelled = c.wait(active, "cancelled")
    until(lambda: not child.exists())
    assert not c.rows(cancelled)
    if resident:
        (root / "resume").touch()
        c.enable(True)
        c.wait(c.upload(tone(32000), 2000000), "succeeded")
        assert boots(root)[-1] != warm and (Path("/proc") / boots(root)[-1]).exists()
    print("末窗失败不发布、显式重试、手工修订、静音、超限和撤权均通过。", flush=True)
    return path, done, rows


def remove_marker(folder: Path, name: str) -> None:
    marker = folder / name
    assert (
        name in ("partial", "slow")
        and marker.resolve() == folder / name
        and folder.parent == Path("/var/tmp")
        and folder.name.startswith("ear-speech-")
        and marker.stat().st_size == 0
    )
    marker.unlink()


def check(root: Path, args: argparse.Namespace, dsn: str, resident: bool) -> None:
    source, approved, runtime = root / "source", root / "approved", root / "runtime"
    package = [sys.executable, "-EBs", ROOT / "build_package.py"]
    digest = run(
        *package,
        "build",
        source,
        args.decoder_bin,
        fixture_peer(root, resident=resident),
        "--fixture",
        *(["--resident"] if resident else []),
    )
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    cfg = root / "ear.toml"
    cfg.write_text(
        f'[server]\nport={port}\n[auth]\nregistration_enabled=true\n[storage]\ndsn={json.dumps(dsn)}\ndirectory="files"\n'
    )
    cfg.chmod(0o600)

    def ear(script: str, *params: str | Path) -> str:
        return run(args.ear_python, "-EBs", script, *params, cwd=args.ear)

    tenon = [args.tenon, "--root", runtime]

    def manage(*params: str | Path) -> None:
        run(*tenon, *params)

    instance = ear("main.py", "--config", cfg, "--init").split("：")[-1]
    ear("tenon_packages.py", root / "platform")
    manage("inspect", source)
    ear("app_deploy.py", "stage-processor", source, approved)
    assert len(digest) == 64 and run(*package, "check", approved, "--staged") == digest
    manage("install", root / "platform/core", "--approve")
    manage("install", approved, "--approve")
    ear(
        "app_deploy.py",
        "register-processor",
        approved,
        "--config",
        cfg,
        "--approve",
        "--expected-fingerprint",
        digest,
    )
    deps = root / "additional.toml"
    deps.write_text(ear("app_deploy.py", "requirements", "--config", cfg) + "\n")
    (runtime / "config" / f"{CORE}.toml").write_text(
        f"config_path={json.dumps(str(cfg))}\n"
    )
    manage("set-requires", CORE, deps)
    for provider, consumer, svc in [
        (CORE, MODULE, "ear.task_context"),
        (MODULE, CORE, "demo.speech"),
    ]:
        manage("grant", provider, "provide", svc)
        manage("grant", consumer, "consume", svc)
    manage("enable", CORE)
    manage("enable", MODULE)
    client = Client(port)

    @contextmanager
    def running() -> Generator[None]:
        with subprocess.Popen(
            [*tenon, "run"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, text=True
        ) as host:

            def ready() -> bool:
                if host.poll() is not None:
                    raise RuntimeError("Tenon 提前退出")
                try:
                    info = client.request("GET", "/info")
                except ConnectionError, TimeoutError:
                    return False
                # 即使有端口竞争，也绝不向未经核对的已有服务注册或上传。
                assert info["instance_id"] == instance and info["mode"] == "normal"
                return True

            try:
                until(ready)
                yield
            finally:
                if host.poll() is None:
                    try:
                        host.communicate("stop\n", timeout=30)
                    except subprocess.TimeoutExpired:
                        host.kill()
                        host.wait()
                        raise
            assert host.returncode == 0

    with running():
        path, done, rows = exercise(root, client, Client(port), resident, args.quick)
    assert not (Path("/proc") / boots(root)[-1]).exists()
    with running():
        until(lambda: client.entry()["availability"] == "available")
        assert client.wait(path, "succeeded") == done and client.rows(done) == rows
        print("宿主重启后，原会话、批次及记录逐项一致。", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--ear", required=True, type=Path, help="受信 Ear Server 源码根目录"
    )
    parser.add_argument(
        "--ear-python",
        required=True,
        type=Path,
        help="其已同步依赖的 Python 3.14 解释器",
    )
    parser.add_argument("--tenon", required=True, type=Path, help="受信 Tenon 二进制")
    parser.add_argument("--decoder-bin", type=Path, required=True)
    parser.add_argument("--quick", action="store_true", help="仅跳过 64 秒跨租期实验")
    args = parser.parse_args()
    if not __debug__ or sys.version_info < (3, 14) or os.getuid() == 0:
        parser.error("此验收工具要求非 root、Python 3.14+，且不关闭断言")
    args.ear = args.ear.resolve(strict=True)
    args.ear_python = (
        args.ear_python.absolute()
    )  # 保留虚拟环境入口，不解析到系统解释器。
    args.tenon = args.tenon.resolve(strict=True)
    args.decoder_bin = args.decoder_bin.resolve(strict=True)
    for resident in (False, True):
        print("resident-v1" if resident else "one-shot", flush=True)
        with tempfile.TemporaryDirectory(prefix="ear-speech-", dir="/var/tmp") as temp:
            root = Path(temp)
            with database(root) as dsn:
                check(root, args, dsn, resident)
