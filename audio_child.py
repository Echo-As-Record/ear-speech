"""Linux decoder launcher. Set process limits before exec, never from a threaded preexec_fn."""

import os
import resource
import sys

# 与 shell 的“找到程序但无法执行”一致，保留给启动阶段，不作坏音频处理。
LAUNCH_FAILED = 126


def launch() -> None:
    for kind, limit in (
        (resource.RLIMIT_AS, 512 << 20),
        (resource.RLIMIT_CPU, 25),
        (resource.RLIMIT_CORE, 0),
        (resource.RLIMIT_FSIZE, 0),
        (resource.RLIMIT_NOFILE, 32),
    ):
        _, hard = resource.getrlimit(kind)
        if hard != resource.RLIM_INFINITY:
            limit = min(limit, hard)
        resource.setrlimit(kind, (limit, limit))
    os.execve(sys.argv[1], sys.argv[1:], {})


if __name__ == "__main__":
    try:
        launch()
    except OSError, ValueError, OverflowError, MemoryError, RuntimeError:
        # 设置资源限额或 execve 失败，不泄露异常、路径或环境。
        os._exit(LAUNCH_FAILED)
