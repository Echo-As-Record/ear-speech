"""可选端到端验收。只接收可信工具路径，始终创建临时实例和合成账号。"""

import argparse
import hashlib
import http.client
import json
import os
import re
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
API = "/api/dev0-2"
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
        "cluster_name=ear_integration",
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
            return probe.returncode == 0 and probe.stdout.strip() == "ear_integration"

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
                    f"{method} {path.partition('?')[0]}: HTTP {reply.status}，预期 {status}"
                )
            return {} if status == 204 else json.loads(data)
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
        return f"{API}/processing?raw_data_id={raw}&processor={MODULE}&limit=1"

    def entry(self) -> Frame:
        # Ready 不等于 Core 已探测并准入；离线处理器不在功能列表。
        def online() -> Frame | None:
            return next(
                (
                    m
                    for m in self.request("GET", API + "/modules")["modules"]
                    if m["id"] == MODULE
                ),
                None,
            )

        return until(online)

    def grant(self) -> Frame | None:
        return next(
            (
                g
                for g in self.request("GET", API + "/users/me/module-grants")["grants"]
                if g["id"] == MODULE
            ),
            None,
        )

    def enable(self) -> None:
        entry = self.entry()
        updated = self.request(
            "PUT",
            f"{API}/users/me/module-grants/{MODULE}",
            {
                "base_policy_revision": entry["policy_revision"],
                "confirm_inputs": True,
            },
        )
        grant = self.grant()
        assert (
            grant
            and grant["granted_inputs"] == updated["granted_inputs"]
            and updated["granted_inputs"]
        )

    def revoke(self) -> None:
        grant = self.grant()
        assert grant
        self.request(
            "DELETE",
            f"{API}/users/me/module-grants/{MODULE}?base_policy_revision={grant['policy_revision']}",
            status=204,
        )
        assert self.grant() is None and self.entry()["granted_inputs"] == []

    def wait(self, path: str, state: str, budget: float = 15) -> Frame:
        def poll() -> Frame | None:
            page = self.request("GET", path)
            assert page["next_cursor"] is None
            task = page["items"][0] if page["items"] else None
            if (
                task
                and task["status"] in ("succeeded", "failed", "cancelled", "rejected")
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
    root: Path, c: Client, beta: Client, quick: bool
) -> tuple[str, Frame, list[Frame]]:
    c.login("alpha")
    beta.login("beta")
    assert c.entry()["granted_inputs"] == beta.entry()["granted_inputs"] == []
    assert c.grant() is beta.grant() is None
    before = c.upload(tone(16000), 1000000)
    c.enable()
    assert c.request("GET", before) == {"items": [], "next_cursor": None}
    cross = not quick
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
            and x["producer_version"] == "0.5.0"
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
        "无心跳连续执行超过 60 秒。" if cross else "",
        flush=True,
    )
    (first,) = boots(root)
    assert not (Path("/proc") / first).exists()
    beta.enable()
    for client in (c, beta, beta, c):
        previous = boots(root)
        item = client.wait(client.upload(tone(32000), 2000000), "succeeded")
        assert item["result_count"] == item["attempts"] == 1
        assert not (c if client is beta else beta).rows(item)
        current = boots(root)
        assert current[:-1] == previous and not (Path("/proc") / current[-1]).exists()
    print("同账号、跨账号均逐任务启动并回收识别进程。", flush=True)
    (root / "partial").touch()
    retry = c.upload(payload, 38000000)
    failed = c.wait(retry, "failed")
    assert (
        failed["result_count"] is None
        and "rejection" not in failed
        and failed["failure"]
        and not c.rows(failed)
    )
    remove_marker(root, "partial")
    req = {
        "request_id": str(uuid.uuid7()),
        "policy_revision": c.entry()["policy_revision"],
        "retry_processing_id": failed["id"],
        "raw_data_id": failed["raw_data_id"],
        "processor": MODULE,
    }
    c.request("POST", API + "/processing", req)
    retried = c.wait(retry, "succeeded")
    assert (
        retried["id"] == failed["id"]
        and retried["attempts"] == 2
        and len(c.rows(retried)) == 2
    )
    assert c.request("POST", API + "/processing", req) == retried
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
    assert (
        blank["result_count"] == 0
        and "rejection" not in blank
        and blank["failure"] is None
        and not c.rows(blank)
    )
    before_reject = boots(root)
    for data, span, reason in (
        (tone(61 * 16000), 61000000, "input-too-large"),
        (silent[:-1], 1000000, "invalid-input"),
        (silent, 2000000, "invalid-input"),
        (silent, 1001001, "invalid-input"),
        (silent, None, "invalid-input"),
    ):
        bad = c.wait(c.upload(data, span), "rejected")
        assert bad["failure"] is bad["result_count"] is None and not c.rows(bad)
        assert (
            bad["rejection"]["reason"] == reason and bad["rejection"]["message"].strip()
        )
    assert boots(root) == before_reject
    (root / "pause").touch()
    active = c.upload(tone(32000), 2000000)
    pid = root / "pid"
    until(lambda: pid.is_file() and pid.stat().st_size)
    child = Path("/proc") / pid.read_text()
    assert child.exists() and boots(root)[-1] == child.name
    queued = c.upload(tone(32000), 2000000)
    c.wait(queued, "queued")
    c.revoke()
    assert c.wait(queued, "cancelled")["attempts"] == 0
    assert child.exists()
    assert not c.request("GET", c.upload(tone(32000), 2000000))["items"]
    (root / "resume").touch()
    finished = c.wait(active, "succeeded")
    assert len(c.rows(finished)) == 1
    until(lambda: not child.exists())
    c.enable()
    c.wait(c.upload(tone(32000), 2000000), "succeeded")
    assert (
        boots(root)[-1] != child.name and not (Path("/proc") / boots(root)[-1]).exists()
    )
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


def check(root: Path, args: argparse.Namespace, dsn: str) -> None:
    source, runtime = root / "source", root / "runtime"
    package = [sys.executable, "-EBs", ROOT / "build_package.py"]
    name = run(
        *package, "build", source, args.decoder_bin, fixture_peer(root), "--fixture"
    )
    assert name == run(*package, "check", source) == "测试替身（非识别）"
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    cfg = root / "ear.toml"
    cfg.write_text(
        f'[server]\nport={port}\n[auth]\nregistration_enabled=true\n[storage]\ndsn={json.dumps(dsn)}\ndirectory="files"\n'
    )
    cfg.chmod(0o600)

    instance = run(
        args.ear_python,
        "-EBs",
        "-m",
        "tests.integration.standard_core",
        "--config",
        cfg,
        "--output",
        root / "platform",
        cwd=args.ear,
    )
    assert str(uuid.UUID(instance)) == instance
    tenon = [args.tenon, "--root", runtime]

    def manage(*params: str | Path) -> None:
        run(*tenon, *params)

    # 这里只自动批准本轮生成的两个合成测试包，不能照搬为真实安装审批。
    for folder in (root / "platform/core", source):
        report = run(*tenon, "inspect", folder)
        (fingerprint,) = re.findall(
            r"^fingerprint=(sha256-v1:[a-f0-9]{64})$", report, re.MULTILINE
        )
        install = (
            "install",
            folder,
            "--approve",
            "--expected-fingerprint",
            fingerprint,
        )
        if folder == source:
            # 审核后即使只改变 SDK 一个字节，也不能沿用先前的批准值。
            sdk = source / "tenon_sdk.py"
            original = sdk.read_bytes()
            try:
                sdk.write_bytes(original + b"\n")
                mismatch = subprocess.run(
                    [*tenon, *install], check=False, capture_output=True, timeout=15
                )
                assert mismatch.returncode > 0
            finally:
                sdk.write_bytes(original)
        manage(*install)
    (runtime / "config" / f"{CORE}.toml").write_text(
        f"config_path={json.dumps(str(cfg))}\n"
    )
    for provider, consumer, svc in [
        (CORE, MODULE, "ear.task_context"),
        (MODULE, CORE, "ear.processor"),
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
                    info = Client(port).request("GET", "/info")
                except ConnectionError, TimeoutError:
                    return False
                # 即使有端口竞争，也绝不向未经核对的已有服务注册或上传。
                assert info["instance_id"] == instance and info["mode"] == "normal"
                assert API.removeprefix("/api/") in info["api_versions"]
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
        path, done, rows = exercise(root, client, Client(port), args.quick)
    assert not (Path("/proc") / boots(root)[-1]).exists()
    with running():
        assert client.entry()["granted_inputs"]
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
    parser.add_argument("--quick", action="store_true", help="仅跳过 64 秒无心跳实验")
    args = parser.parse_args()
    if not __debug__ or sys.version_info < (3, 14) or os.getuid() == 0:
        parser.error("此验收工具要求非 root、Python 3.14+，且不关闭断言")
    args.ear = args.ear.resolve(strict=True)
    args.ear_python = (
        args.ear_python.absolute()
    )  # 保留虚拟环境入口，不解析到系统解释器。
    args.tenon = args.tenon.resolve(strict=True)
    args.decoder_bin = args.decoder_bin.resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="ear-speech-", dir="/var/tmp") as temp:
        root = Path(temp)
        with database(root) as dsn:
            check(root, args, dsn)
