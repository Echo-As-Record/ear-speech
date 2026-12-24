# 三层验收

[首页](../README.md) · [交付](delivery.md) · [CI](../.github/workflows/check.yml)

## 一、独立工程

在仓库根目录使用非 root Linux 账号。`/var/tmp` 需要允许执行合成测试程序。模块与 Core 必须使用不同的 Python 环境；模块只依赖锁定的 Tenon SDK。

```sh
uv sync --locked --no-dev --python 3.14
uv run --no-sync python -B -m unittest -v
```

测试覆盖打包、自检、模型和运行模式、PCM 窗口、采样时钟、重复或不完整回复、撤权、超时及子进程回收。模型方法由测试替身代替；不会启动实际推理或使用用户材料。

## 二、真实解码

另备支持 AAC 编码的系统 FFmpeg，仅用于生成合成输入。受限解码器需要 GCC、Make、binutils、Python 3.14 和可执行的临时目录。以下示例在新目录构建，不覆盖已有工具。请保留 `work` 的值供第三步使用。

```sh
set -eu
work=$(mktemp -d)
printf '测试工具目录：%s\n' "$work"
uv run --no-sync python -IB tools/build_decoder.py --output "$work/decoder"
uv run --no-sync python -B -m tests.audio --decoder-bin "$work/decoder/bin" --encoder /usr/bin/ffmpeg
```

[构建脚本](../tools/build_decoder.py)下载并校验固定源码，或通过 `--sources` 使用本地已核验的 FFmpeg 7.1.6 和 musl 1.2.6 压缩包。产物只开放 `fd` 和 `pipe`，不能拿系统通用工具作为受限解码器。[音频用例](../tests/audio.py)检查单、双声道 WAV / AAC 归一化、损坏输入、歧义音轨和 30 分钟 AAC 的 60 个连续解码窗口。长输入只验解码，不扩大 60 秒的转写上限。

## 三、真实宿主 + 隔离 Ear 实例

需要 Docker、Git、Rust 1.91.1 或兼容工具链，且能拉取 `postgres:17-alpine`。不要在生产机器上运行未经审阅的代码。下面只取公开固定版本，不引用开发机上的其他检出：

```sh
: "${work:?请先完成第二步}"
fetch_at() {
  git init -q "$work/$1"
  git -C "$work/$1" fetch --depth=1 "https://github.com/Echo-As-Record/$1.git" "$2"
  git -C "$work/$1" checkout -q --detach FETCH_HEAD
  test "$(git -C "$work/$1" rev-parse HEAD)" = "$2"
}
fetch_at tenon-host 2a120cbbf22b080ad6cc1746eb320067976c1a5d
fetch_at Echo-As-Record 64030498ccd6a8def6e8f7b94e78ba448bae4f54
cargo build --manifest-path "$work/tenon-host/Cargo.toml" --release --locked
UV_PROJECT_ENVIRONMENT="$work/core-env" uv sync --project "$work/Echo-As-Record" --locked --no-dev --python 3.14
docker pull postgres:17-alpine
uv run --no-sync python -B -m tests.live \
  --ear "$work/Echo-As-Record" --ear-python "$work/core-env/bin/python" \
  --tenon "$work/tenon-host/target/release/tenon" --decoder-bin "$work/decoder/bin"
```

[联调驱动](../tests/live.py)按模板使用独立运行根、非联网临时 PostgreSQL 和回环 HTTP。只通过 Core 公开 CLI、HTTP 及 Tenon 服务交互，不导入 Core 私有源码，不接受现有实例、真实原件、用户令牌或模型路径。驱动会自行清理临时实例；手工准备的工具目录由你保管，用完核对路径后清理。

两种模式都使用明确标记为 `synthetic-protocol-only` 的本地替身。检查首次授权不补扫、跨账号隔离、重传、38 秒两窗一批、第二窗失败不得部分发布、显式重试与修订冲突、静音、超限、撤权和宿主重启。单次模式还模拟跨 60 秒初始租期，短驻留模式检查分区和进程复用。两条验收命令可分别使用 `--quick` 跳过长解码或跨租期用例，不能代替完整验收。
