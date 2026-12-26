# 环境音验收

[首页](../README.md) · [CI](../.github/workflows/check.yml)

## 离线测试

在仓库根目录用非 root Linux 账号运行，不使用录音、模型、数据库或现有实例：

```sh
python3.14 -BS -m unittest -v
uvx ruff@0.17.7 check .
uvx ruff@0.17.7 format --check .
uvx pyright@1.1.414 --pythonpath "$(command -v python3.14)"
```

- [原件流](../tests/test_source.py)：本地 Unix 套接字，只连一次，检查密钥、长度、EOF 和摘要。
- [受限解码](../tests/test_decoder.py)：声明时长正负 100 ms 边界、末尾裁剪、无缝播放标签、只读输入、进程限制、超时与取消回收。
- [事件检测](../tests/test_ambient.py)：将[向量](../tests/ambient.vectors.json)中的 `runs` 按 `[类别 ID, 起帧, 终帧不含, 分数]` 展开为 10 ms 分数，与 `expected_ms` 的毫秒区间和峰值对照。另验 5/15/30 分钟覆盖、设置快照、末窗失败和 4096 条 / 8 MiB 限额。

## 真实解码，合成分数

需要 GCC、Make、binutils 和支持 AAC 编码的 FFmpeg。系统 FFmpeg 只用于生成合成输入；实际解码使用[构建工具](../tools/build_decoder.py)校验源码并构建的静态程序，只开放 `fd` 和 `pipe`。已有 FFmpeg 7.1.6 和 musl 1.2.6 源码归档时可给构建命令追加 `--sources 目录`。

```sh
work=$(mktemp -d)
python3.14 -IB tools/build_decoder.py --output "$work/decoder"
python3.14 -BS -m tests.audio --decoder-bin "$work/decoder/bin" --encoder "$(command -v ffmpeg)"
```

[验收脚本](../tests/audio.py)检查 WAV、AAC、单双声道、重采样、截断输入、多音轨和 AAC 中间 20 ms 断点。把匿名 PCM 文件交给环境音处理器，验证 199 ms 尾窗不产生事件、200 ms 恰好达标，以及 30 分钟录音的 60 窗。`--quick` 跳过长录音。用完核对并清理本次临时目录。

[解码入口](../modules/ambient/decoder.py)要求传入原件的采集时长 `span`。默认从模块自身的 `bin/` 取 `ffprobe` 和 `ffmpeg`；离线验收传入刚构建的工具目录，不从系统 PATH 查找解码程序。模块不再维护独立的外部工具摘要配置。

FFmpeg 可能成功读取截断的 MP4 尾部，也可能忽略短暂的时间断点。因此保留外层长度与 AAC 时间连续性检查，不再解析嵌套容器、遍历 WAV 数据块或逐包核对文件位置。100 ms 只用于比对有效音频与采集时长，不能用来容忍解码短读。

## 真实 PANNs 推理

仅显式执行，不在常规单测或 CI 下载模型。以下是构建机上的验证步骤，不是最终用户的安装要求。沿用上节的 `work` 和受限解码器，使用 Linux CPython 3.14、uv。模型权重约 327 MB，模型和运行环境均留在仓库外。

```sh
: "${work:?请先完成受限解码器构建}"
uv venv --python 3.14 "$work/cpu"
uv pip install --python "$work/cpu/bin/python" --only-binary :all: -r tools/panns-cpu.txt
python3.14 -BS -m tools.prepare_panns --output "$work/models"
"$work/cpu/bin/python" -B -m tests.panns --assets "$work/models" \
  --decoder-bin "$work/decoder/bin" --encoder "$(command -v ffmpeg)"
```

[资源准备工具](../tools/prepare_panns.py)按[原模型清单](https://github.com/Echo-As-Record/Echo-As-Record/blob/26563fb584af16a3d98e507a71804cced6a80e8c/modules/preprocessing/recording/runtime/assets.json#L104-L115)取得权重和标签。若已有 `panns.pth`、`class_labels_indices.csv`，准备命令追加 `--sources 目录` 即只从本地复制。核对长度与 SHA-256 后才生成目标目录，不覆盖已有目录。仅准备阶段需要获取资源；运行时缺失或校验失败即报错，不联网补齐。使用完毕后核对并清理临时目录。

[程序入口](../modules/ambient/panns.py) `analyze` 是单任务同步调用，不在 RPC 事件循环内执行。默认模型目录为模块下的 `models/`。每次调用用同一个已校验的文件句柄执行 `torch.load(weights_only=True, map_location="cpu")`，按 CSV 索引绑定类别。短尾只为池化补足 320 ms，输出裁为实际采样数除以 160 向上取整；整 10 ms 边界不保留额外的 STFT 末帧。

[推理验收](../tests/panns.py)只生成合成输入：静音 WAV 应返回零条；30.2 秒 WAV 和 AAC 均需产生 `Sine wave` 候选，时间不得越过录音或分窗边界。模型在 [PyTorch 和 torchaudio CPU 环境](../tools/panns-cpu.txt)直接使用检查点内的频谱核、Mel 滤波器和网络权重，不依赖上游包的联网初始化。测试通过不代表真实环境音准确率或吞吐量达标。

**可选的上游对照**：另建同版本 CPU 环境，加装 `panns-inference==0.1.1`、`torchlibrosa==0.1.0`、`librosa==0.11.0`，给验收命令追加 `--reference`。用临时 HOME 提供已验证的标签表，以[原先的模型参数](https://github.com/Echo-As-Record/Echo-As-Record/blob/26563fb584af16a3d98e507a71804cced6a80e8c/modules/preprocessing/recording/runtime/recognize.py#L212-L258)比对类别顺序及五组窗口的全部有效分数（`rtol=1e-5`、`atol=1e-6`）。发布前仍需在 Linux ARM64 验证自足运行环境以及[再分发条件](../NOTICE)。

## 装配与宿主验收

[模块入口](../modules/ambient/main.py)使用随包的 Tenon Python SDK 处理标准流，不导入 Ear。按 [Core 任务协议](https://github.com/Echo-As-Record/Echo-As-Record/blob/2932cb316a3a4157d30d8066cd13e9b9d059af41/docs/development/live-tasks.md)处理一次 `start`。在领取时的绑定上读取原件，在匿名文件中解码；[单次推理进程](../modules/ambient/worker.py)只接收只读 PCM、采样数、时间和设置，不接触 Core 句柄或密钥。仅在正常退出后发送候选。[协议单测](../tests/test_module.py)覆盖调用方、设置、连续派单、换绑、取消回收、错误和不明回执。

以下只在非 root Linux 构建机执行。使用同一目标架构的便携 CPython 3.14、原生 CPU 依赖和解码器，不复制已有虚拟环境。`TENON_SRC` 是 [Tenon 固定检出](https://github.com/Echo-As-Record/tenon-host/tree/f219643ad5ac42f9b418a0eafac7bf1f1f4b4157)，`EAR_SRC` 是 [Core 固定检出](https://github.com/Echo-As-Record/Echo-As-Record/tree/2932cb316a3a4157d30d8066cd13e9b9d059af41)，二者均使用绝对路径。沿用上节 `work` 中已准备的模型和解码器。

```sh
set -eu
: "${work:?}" "${TENON_SRC:?}" "${EAR_SRC:?}"
uv python install 3.14 --install-dir "$work/python" --no-bin
uv pip install --python 3.14 --target "$work/packages" --only-binary :all: -r tools/panns-cpu.txt
python3.14 -BS -m tools.pack "$work/ear.audio" \
  --python "$work/python/cpython-3.14-linux-$(uname -m)-gnu" --packages "$work/packages" \
  --tenon "$TENON_SRC" --decoder "$work/decoder" --models "$work/models"
python3.14 -BS -c 'from tests.audio import tone; import sys; sys.stdout.buffer.write(tone(32000))' > "$work/tone.wav"
```

[装配器](../tools/pack.py)只接受新目标目录。Python、依赖和解码器目录必须是本次构建专用、可信且审阅过的输入，不得混入账号数据或凭据。核对 SDK 及许可证摘要、模型摘要、静态解码器和协议限制，保留第三方声明。清单直接启动包内解释器，不使用系统 `PATH`。`packages` 中的 Python 依赖只加载到推理进程。成品较大，构建与验收需要预留数 GiB；逐文件同步较慢的磁盘可能触发 Core 验收工具的安装超时。

在 Core 目录按[官方验收说明](https://github.com/Echo-As-Record/Echo-As-Record/blob/2932cb316a3a4157d30d8066cd13e9b9d059af41/docs/development/tenon.md#模块作者验收)构建宿主、准备开发环境，使用 Docker 的 `postgres:17-alpine`。先静态检查：

```sh
TENON="$TENON_SRC/target/release/tenon"
cargo build --manifest-path "$TENON_SRC/Cargo.toml" --locked --release
uv run --project "$EAR_SRC" --directory "$EAR_SRC" --locked python -m tools.ear_check package "$work/ear.audio" --tenon "$TENON"
```

独立审核包和完整指纹后，才可把核准值填入 `APPROVED`，在临时实例执行合成任务。不要自动把检查输出当作批准。此命令会运行真实模型，不接入已有实例；零条也是合法的业务结果，但本例应检测到音调。

```sh
uv run --project "$EAR_SRC" --directory "$EAR_SRC" --locked python -m tools.ear_check processor "$work/ear.audio" \
  --tenon "$TENON" --approve "${APPROVED:?需核准 sha256-v1 指纹}" --module ear.audio.ambient \
  --input "$work/tone.wav" --type audio --media-type audio/wav --duration-ms 2000 --timeout 120
```

常规 CI 不下载真实模型或启动此验收。ARM64 实机验证、私人材料与部署需另行授权。
