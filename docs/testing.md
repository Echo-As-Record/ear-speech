# 三层验收

[首页](../README.md) · [交付](delivery.md) · [CI](../.github/workflows/check.yml)

## 下一版交接条件

下面是[环境音首期](../README.md#下一版声音包协议草案尚未交付)的准备和验收清单，不表示当前 0.5.0 已支持环境音。本文后续命令仍针对原型。

**交给独立开发者之前**：

- 以当前仓库的受审提交为工作起点，按[公开任务协议](https://github.com/Echo-As-Record/Echo-As-Record/blob/2932cb316a3a4157d30d8066cd13e9b9d059af41/docs/development/live-tasks.md)与[设置声明](https://github.com/Echo-As-Record/Echo-As-Record/blob/2932cb316a3a4157d30d8066cd13e9b9d059af41/docs/development/role-services.md#个人业务设置声明)实现，使用下文 [CI](../.github/workflows/check.yml) 中完整 `EAR_COMMIT` 和锁定的 Tenon 提交。启动前再次确认对应 PR、分支和基线兼容，不依赖同机其他检出。原型联调不等于正式包验收。
- 先单独装配 `ear.audio.ambient`。现有原型装配器绑定转写入口，不能靠伪造入口绕过；沿用独立受限解码，不导入旧组合引擎，不改旧格式。运行身份、授权与回退见[产品边界](../README.md#下一版声音包协议草案尚未交付)。
- 下方合成向量已接入业务测试。下一步在隔离环境联调处理器入口和发布协议，再接入核准的本地 PANNs。临时原件、模型进程和可变状态都只属于本次执行；不得保留上一份原件或跨窗事件状态。

**独立开发的验收目标**：只改声音仓库，围绕固定的公开服务编写程序；Core 和宿主仅用于隔离联调。使用合成资料，不接入现有实例。需要公共契约变更时回到主线讨论，不直接修改上游。

| 检查 | 预期 |
|---|---|
| 只有环境音模块，无转写模型、说话人模型或用户账号凭据 | 独立安装、准入、按授权处理，未授权或重传不派新任务 |
| 窗内分数恰为 0.5，分别持续 19 帧、20 帧 | 前者无事件，后者一条 200 ms 记录 |
| 同类事件跨窗，左右分别为 10 + 15、10 + 20、20 + 25 帧 | 每窗独立过滤，依次为零条、仅右窗一条、两条；不合并，不补偿边界处被过滤的短片段 |
| 同一时间命中 `Speech` 和 `Rain`，两类都达标 | `all` 保留两条，`exclude_speech` 仅保留雨声；同窗其他类别、其他账号和已开始任务不受影响 |
| 异类重叠、静音、尾窗不足、长录音 | 不同类别独立计时；无命中为零条；不超出实际时长；整段处理而非只取开头 |
| 后窗失败、超量、撤权、重启 | 失败不发布半批，不重放未知结果；账号撤权后已领取者正常完成，排队项取消；失联按中断处理 |
| 旧包退出或回退、未来两处理器共同安装 | 不继承旧身份或输入授权；同一录音分别核对两个批次，撤销一方不影响另一方 |

分开报告协议替身、真实解码、真实 PANNs 正负样本和连续负载。框架测试不证明识别质量；执行真实推理、使用私人录音或部署均需另行授权。

## 环境音契约样例

[待实现模块的完整描述](../tests/contracts/ambient.description.json)包含输入、输出、格式、模板与用户设置。Module ID 为 `ear.audio.ambient`，记录格式按现有三段式 `命名空间.名称.v版本` 使用 `ear_audio.ambient.v1`，不是四段式模块名加版本。首次登记后不得原地改变。账号、ID、生产者、批次和来源由 Core 写入；记录保留 `class_id`、原始 `label`、`taxonomy`、峰值 `score` 和能区分权重及后处理版本的 `model_version`。分数不是校准概率。

[固定向量和记录样本](../tests/contracts/ambient.vectors.json)均为合成数据。`runs` 各项是 `[类别 ID, 全局起帧, 终帧不含, 分数]`，每帧 10 ms，未列出即无命中。`expected_ms` 为 `[类别 ID, 起点毫秒, 终点不含, 峰值]`，相对 `clock_origin`。按窗截取后裁到实际录音末端，再按实际覆盖毫秒比较最短时长；不向下取整阈值。相同类别的连续达标帧构成一段，分数取最大值。不同类别独立，比较结果时不依赖同刻类别顺序。全保留不是保留逐帧矩阵；只去除 `Speech` 不删除其他类别。按固定类别表校对 ID，不按译名匹配。

[契约测试](../tests/test_ambient_contract.py)检查样本自洽性。[业务测试](../tests/test_ambient.py)将各组 `runs` 展开为逐类分数，调用[环境音处理逻辑](../modules/ambient/processor.py)后与 `expected_ms` 和完整记录样本对照。按下节同步环境后可单独运行：

```sh
uv run --no-sync python -B -m unittest -v tests.test_ambient_contract tests.test_ambient
```

采用[包模板的业务与宿主分层](https://github.com/Echo-As-Record/ear-package-template/tree/1dc0d49703f33da09ede2912b5fcf32066ef48de/modules/text_count)。`process` 接收从起点开始的完整 16 kHz 单声道 PCM16 流、实际采样数、带时区的采集起点、完整个人设置快照和本次模型会话。不要把旧转写的解码分块直接当检测窗：它会为不足一秒的尾段移动边界。环境音从第零帧起每 480000 个采样切窗，末窗按实际长度处理。适配器负责核验固定分类表及模型版本，每类返回恰好覆盖本窗的 10 ms 分数，去掉补零多出的帧。业务层不依赖转写入口或 Core。

合成测试覆盖 5/15/30 分钟整段、单次会话、末窗故障和超量不返回部分候选。不代表真实 PANNs、进程回收或宿主发布已验收；后续仍须验证完成前不可见、失败整批回滚和未知结果不重放。跨任务常驻另行评估。

## 一、独立工程

在仓库根目录使用非 root Linux 账号。`/var/tmp` 需要允许执行合成测试程序。模块与 Core 必须使用不同的 Python 环境；模块只依赖锁定的 Tenon SDK。

```sh
uv sync --locked --no-dev --python 3.14
uv run --no-sync python -B -m unittest -v
```

测试覆盖打包、自检、标准处理器描述、逐任务识别进程、PCM 窗口、1 毫秒时间容差、重复或不完整回复、打回、换绑、超时及进程回收。模型方法由测试替身代替；不会启动实际推理或使用用户材料。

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

需要 Docker、Git、Rust 1.91.1 或兼容工具链，且能拉取 `postgres:17-alpine`。不要在生产机器上运行未经审阅的代码。下面只取公开固定版本，不引用开发机上的其他检出。`EAR_COMMIT` 必须锁定支持 `ear.processor` 2.0、`ear.task_context` 3.0 的配套 Core 完整提交；发布前同步 [CI](../.github/workflows/check.yml)。该修订须提供 `tests.integration.standard_core` 测试入口。

```sh
: "${work:?请先完成第二步}"
fetch_at() {
  git init -q "$work/$1"
  git -C "$work/$1" fetch --depth=1 "https://github.com/Echo-As-Record/$1.git" "$2"
  git -C "$work/$1" checkout -q --detach FETCH_HEAD
  test "$(git -C "$work/$1" rev-parse HEAD)" = "$2"
}
fetch_at tenon-host f219643ad5ac42f9b418a0eafac7bf1f1f4b4157
fetch_at Echo-As-Record "${EAR_COMMIT:?请核对 CI 固定的 Ear 修订}"
cargo build --manifest-path "$work/tenon-host/Cargo.toml" --release --locked
UV_PROJECT_ENVIRONMENT="$work/core-env" uv sync --project "$work/Echo-As-Record" --locked --no-dev --python 3.14
docker pull postgres:17-alpine
uv run --no-sync python -B -m tests.live \
  --ear "$work/Echo-As-Record" --ear-python "$work/core-env/bin/python" \
  --tenon "$work/tenon-host/target/release/tenon" --decoder-bin "$work/decoder/bin"
```

[联调驱动](../tests/live.py)使用独立运行根、无网络的临时 PostgreSQL 和回环 HTTP。数据库只通过新建的 Unix 套接字访问，库名 `package_test`、集群标记 `ear_integration`。独立 Ear 解释器在其源码目录运行一次 `-EBs -m tests.integration.standard_core --config CONFIG --output OUT`，生成 `OUT/core` 并输出实例 UUID。两包分别经 Tenon `inspect` 后绑定指纹安装。核对 `/info` 的实例身份后，才向临时实例注册两个合成账号。驱动不接受已有实例、真实原件、用户令牌或模型路径；会自行清理临时实例，手工准备的工具目录请用完核对后清理。

只使用明确标记为 `synthetic-protocol-only` 的本地替身。检查 `dev0-2` 在线列表、首次授权不补扫、跨账号隔离、重传、38 秒两窗一批、同账号和跨账号逐次启动与回收、第二窗失败无部分记录、显式重试与修订冲突。区分静音成功零条、损坏或超限打回以及运行失败。另验无心跳计算超过 60 秒、撤权时已领取尝试继续而排队项取消、宿主重启回读。两条验收命令可分别用 `--quick` 跳过长解码或跨分钟用例，不能代替完整验收。
