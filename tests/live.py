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
import tomllib
import uuid
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
API = "/api/dev0-1"
CORE = "ear.core.main"


def run(*args, cwd=None, timeout=45):
    return subprocess.check_output(args, cwd=cwd, timeout=timeout, text=True).strip()


def until(probe, timeout=20):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if result := probe():
            return result
        time.sleep(0.1)
    raise TimeoutError("等待合成验收条件超时")


@contextmanager
def database(root):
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
    def __init__(self, port):
        self.port = port
        self.headers = {}

    def request(self, method, path, body=None, status=200, mime="application/json"):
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

    def login(self, name):
        account = {"username": name, "password": secrets.token_hex(16)}
        self.request("POST", API + "/auth/register", account, 201)
        session = self.request(
            "POST", API + "/auth/login", account | {"device_id": str(uuid.uuid7())}
        )
        self.headers = {"Authorization": "Bearer " + session["access_token"]}

    def upload(self, data, kind="text_note"):
        raw = str(uuid.uuid7())
        meta = {
            "id": raw,
            "type": kind,
            "format": None,
            "media_type": "text/plain",
            "file_name": "sample.txt",
            "capture_device_id": str(uuid.uuid7()),
            "started_at": "2026-12-20T12:00:00Z",
            "ended_at": None,
            "timezone": "UTC",
            "source_type": None,
            "source_id": None,
            "capture_note": None,
            "file_size_bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
        }
        boundary = secrets.token_hex(16)
        body = (
            (
                f'--{boundary}\r\nContent-Disposition: form-data; name="metadata"\r\n\r\n{json.dumps(meta)}\r\n'
                f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="sample.txt"\r\nContent-Type: text/plain\r\n\r\n'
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
        return raw


def exercise(client, identity):
    client.login("alpha")

    def entry():
        return next(
            (
                m
                for m in client.request("GET", API + "/modules")["modules"]
                if m["id"] == identity and m["availability"] == "available"
            ),
            None,
        )

    def enable(on):
        module = until(entry)
        change = {
            "base_policy_revision": module["policy_revision"],
            "enabled": on,
            "granted_permissions": [],
            "granted_scope_ids": [],
        }
        return client.request(
            "PUT", f"{API}/modules/{module['installation_id']}/access", change
        )

    def task(raw):
        return client.request("GET", f"{API}/raw-data/{raw}/processing/{identity}")[
            "latest"
        ]

    def done(raw):
        current = task(raw)
        return (
            current
            if current and current["status"] in {"succeeded", "failed", "cancelled"}
            else None
        )

    def results(c, batch):
        return c.request("GET", API + "/records?processing_id=" + batch)["items"]

    assert not until(entry)["enabled"]
    before = client.upload(b"before")
    assert task(before) is None and enable(True)["enabled"]
    assert task(before) is None and task(client.upload(b"other", kind="other")) is None
    raw = client.upload("你好，Ear".encode())
    job = until(lambda: done(raw))
    assert job["status"] == "succeeded" and job["attempts"] == job["result_count"] == 1
    (row,) = results(client, job["id"])
    assert row["raw_data_id"] == raw and row["producer"] == identity
    assert (row["type"], row["evidence"], row["content"]) == (
        "character_count",
        "computed",
        "字符数：6",
    )
    print(f"{identity} → {row['content']}，同 ID 重传未产生第二条记录。", flush=True)
    other = Client(client.port)
    other.login("beta")
    assert results(other, job["id"]) == []
    other.request("GET", API + "/processing/" + job["id"], status=404)
    for data, reason in (
        (b"\xff", "invalid-input"),
        (b"a" * 131073, "input-too-large"),
    ):
        bad = client.upload(data)
        failed = until(lambda raw_id=bad: done(raw_id))
        assert failed["failure"] == reason and results(client, failed["id"]) == []
    assert not enable(False)["enabled"]
    assert task(client.upload(b"off")) is None and results(client, job["id"]) == [row]
    print("默认停用、不补扫、输入筛选、错误不发布、账号隔离和停用后历史回读通过。")


def check(root, args, dsn):
    source, approved, runtime = root / "source", root / "approved", root / "runtime"
    run(sys.executable, "-ISB", ROOT / "tools/pack.py", source)
    doc = tomllib.loads((source / "package.toml").read_text(encoding="utf-8"))
    (module,) = doc["modules"]
    identity = ".".join(
        [doc["package"]["namespace"], doc["package"]["id"], module["id"]]
    )
    service = module["extensions"]["ear"]["processor"]["service"]
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    cfg = root / "ear.toml"
    cfg.write_text(
        f'[server]\nport={port}\n[auth]\nregistration_enabled=true\n[storage]\ndsn={json.dumps(dsn)}\ndirectory="files"\n'
    )
    cfg.chmod(0o600)

    def ear(script, *params):
        return run(args.ear_python, "-EBs", script, *params, cwd=args.ear)

    tenon = [args.tenon, "--root", runtime]

    def manage(*params):
        run(*tenon, *params)

    instance = ear("main.py", "--config", cfg, "--init").split("：")[-1]
    ear("tenon_packages.py", root / "platform")
    manage("inspect", source)
    ear("app_deploy.py", "stage-processor", source, approved)
    assert {f.name for f in approved.iterdir()} == {
        "main.py",
        "package.toml",
        "ear-delivery.json",
    }
    manage("install", root / "platform/core", "--approve")
    manage("install", approved, "--approve")
    ear("app_deploy.py", "register-processor", approved, "--config", cfg, "--approve")
    deps = root / "additional.toml"
    deps.write_text(ear("app_deploy.py", "requirements", "--config", cfg) + "\n")
    (runtime / "config" / f"{CORE}.toml").write_text(
        f"config_path={json.dumps(str(cfg))}\n"
    )
    manage("set-requires", CORE, deps)
    for provider, consumer, svc in [
        (CORE, identity, "ear.task_context"),
        (identity, CORE, service),
    ]:
        manage("grant", provider, "provide", svc)
        manage("grant", consumer, "consume", svc)
    manage("enable", CORE)
    manage("enable", identity)
    client = Client(port)
    with subprocess.Popen(
        [*tenon, "run"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, text=True
    ) as host:

        def ready():
            if host.poll() is not None:
                raise RuntimeError("Tenon 提前退出")
            try:
                info = client.request("GET", "/info")
            except (ConnectionError, TimeoutError):
                return False
            # 即使有端口竞争，也绝不向未经核对的已有服务注册或上传。
            assert info["instance_id"] == instance and info["mode"] == "normal"
            return True

        try:
            until(ready)
            exercise(client, identity)
        finally:
            if host.poll() is None:
                try:
                    host.communicate("stop\n", timeout=30)
                except subprocess.TimeoutExpired:
                    host.kill()
                    host.wait()
                    raise
        assert host.returncode == 0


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
    args = parser.parse_args()
    if not __debug__ or sys.version_info < (3, 14) or os.getuid() == 0:
        parser.error("此验收工具要求非 root、Python 3.14+，且不关闭断言")
    args.ear = args.ear.resolve(strict=True)
    args.ear_python = (
        args.ear_python.absolute()
    )  # 保留虚拟环境入口，不解析到系统解释器。
    args.tenon = args.tenon.resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="ear-template-", dir="/tmp") as temp:
        root = Path(temp)
        with database(root) as dsn:
            check(root, args, dsn)
