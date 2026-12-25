# Ear Speech · 短录音转写处理器

一个 [Ear Package](https://github.com/Echo-As-Record/ear-package-template)，输入是一份录音，输出是零至多条可追溯的 `speech` 记录。**开发和测试不需要模型或真实录音；实际转写需要管理员另行提供受信的识别程序与模型环境。** 本仓库不提供一键部署、权重或远程推理服务。

| 项目 | 约定 |
|---|---|
| Package / Module | `demo.speech` / `demo.speech.main`，版本 0.4.0，保留原模块身份 |
| 入口与清单 | [tenon_speech.py](tenon_speech.py) · [package.toml](package.toml) |
| 支持范围 | 单音轨 AAC-LC M4A/MP4 或 PCM16 WAV，16–48 kHz、单/双声道，1–60 秒，最大 128 MiB 且不超过实例上限 |
| 服务与记录 | 提供 `ear.processor` 1.0，必需 `ear.task_context` 2.0；格式 `demo.speech.v1`，证据 `inferred` |
| 联调依赖 | [CI 固定的 Ear 修订](.github/workflows/check.yml) · [Tenon Host 与 SDK](https://github.com/Echo-As-Record/tenon-host/commit/f219643ad5ac42f9b418a0eafac7bf1f1f4b4157) |

## 先运行独立测试

Linux、非 root、Python 3.14、uv 0.13.6、可执行的临时目录。初次同步需要访问公开 SDK 依赖。无需克隆 Ear、安装数据库或准备模型。

```sh
uv sync --locked --no-dev
uv run --no-sync python -B -m unittest -v
```

[完整测试与 CI](docs/testing.md) · [构建、审批与升级](docs/delivery.md) · [来源和许可](NOTICE) · [Apache-2.0](LICENSE)

## 服务和任务

[清单](package.toml)只声明 Tenon 服务关系。Core 在发现获准绑定后调用 `ear.processor.describe({})`，由[记录契约](speech_contract.py)返回 `inputs`、`outputs` 和 `formats`。声明仍只匹配无格式的 MP4 或 WAV 音频；`demo.speech.v1` 的定义和 `{text}` 模板不变。名称、身份和软件版本来自宿主绑定。可见不等于获权：本人确认允许的输入后才可处理。没有补扫、自动重试、远程推理或跨任务复用模型进程。

- `start({ticket})` 只接收 Core 的本次任务票据。模块随原调用的 `parent_id` 反调 `accept({ticket})`，仅得到句柄及类型、格式、媒体类型、起止时间、时区、字节数。没有账号、采集设备、路径或个人访问令牌。后续操作只用于本次句柄。
- 不支持或损坏的录音通过 `reject` 打回，状态 `rejected`，只附 `input-too-large` 或 `invalid-input` 与固定的公开纯文本说明。处理器或对端运行故障走 `fail`，不冒充输入问题。两者均不产生记录。有效全零 PCM 则正常 `complete`，状态 `succeeded`，记录数为 0。

## 独立装配与审批

本仓库是独立的 Python 3.14 工程。只需要 [Tenon SDK](pyproject.toml) 及[锁文件](uv.lock)，不导入 Ear、不依赖 Core 的 Python 环境。以下示例从**受信源码目录**执行，输出目录必须不存在。`BIN` 是已核准的受限 FFmpeg/FFprobe 目录，`PEER` 是可信本地识别入口，均为绝对路径。构建会检查入口摘要并运行解码器的协议自检，不会启动识别进程。`--fixture` 仅用于明确标记的合成测试替身，不得用于真实识别。

```sh
uv sync --locked --no-dev
uv run --no-sync python -B -m unittest -v test_package
uv run --no-sync python -B build_package.py build /private/source "$BIN" "$PEER"
uv run --no-sync python -B build_package.py check /private/source
```

[构建工具](build_package.py)输出包含运行入口、SDK 与许可证、模块实现、清单和固定工具配置的私有目录；`build`、`check` 均打印模块展示名。成品依赖装配时的本地解释器和包外程序。`check` 只核对布局、配置及外部程序摘要，不执行被检查包、不代替整包审批。请使用 Tenon `inspect` 的指纹独立审核并绑定安装。参见[交付说明](docs/delivery.md)。

## 数据与时间

1. [转写模块](tenon_speech.py)要求有有效结束时间。完整输入最多 128 MiB 且不超过实例限额；归一化后须为 1–60 秒，绝不截取前缀。所有音频均按 1 毫秒容差核对采集跨度和实际解码时长；声明超过 60 秒另加 1 毫秒时，在读取前打回。解码器的长音频回归不代表转写支持长录音。
2. 模块从 1 MiB 顺序窗口接收原件，调用 `verify` 核对实际字节数和摘要后才能[解码](audio_decoder.py)为 16 kHz 单声道 PCM16。解码前、进入识别前、交付每个窗口前均调用 `check` 复核任务。模块核对实际帧数、时差和窗口顺序，最多两窗、每窗 30 秒，临时保留的 PCM 合计最多 1,920,000 字节。`voiced` 在内部只表示 PCM **不是全零**，不是语音活动检测。全零窗跳过模型；非全零窗必须有非空完整结果，返回空或 partial 时整批失败。模型可能漏词、漏句或误判边界，协议完整不保证内容正确。
3. [识别对端](speech_peer.py) 由管理员提供可信的独立可执行入口。每次进入识别都启动新进程，即使连续任务属于同一账号。两窗可共享当次加载，返回候选前必须正常退出。启动和每窗各限 60 秒，正常退出 8 秒。模块对读取、解码阶段设 45 秒停滞上限，模型阶段为 75 秒；只有读取原件窗口、核对摘要、获准开始识别和有序窗口准入才算新进展，心跳和例行轮询不延长时限。执行中仍复核许可与租约，失效时终止本地子进程；已获准交付的字节不能撤回。
4. [记录契约](speech_contract.py) 按原件 16 kHz 帧坐标换算开始和结束 UTC 时间。`data.window` 从零开始，`first_frame` 含、`after_frame` 不含，`speaker` 只在同一批次的**同一窗口内**有意义；不同窗口的 `S01` 不能用来认定同一个人。允许真实重叠发言，拒绝逆序、重复边界及同说话人重复条目。`model` 是模型实施标记，不是生产者模块版本。转写为 `type=speech`、`format=demo.speech.v1`、`evidence=inferred`，用户修改后按现行协议标为 `user_stated`。
5. 最多 100 条、候选 JSON 合计 256 KiB，每条正文最多 16,384 字符且不超过 64 KiB。模块逐窗校验，提交前按原件时钟和模型重建整批候选并核对窗口覆盖。Core 按已准入的描述和任务授权复核，将来源与全部记录在一个事务中提交。缺窗、部分回复、超限、对端异常退出都不能发布前面已成功的片段。不自动补扫、不自动重放、不静默切换模型。

## 单次识别子进程契约

仅受信任的本地标准流适配。启动仅传可执行路径，工作目录为 Tenon 实例私有运行目录，清空环境、关闭额外 FD、丢弃诊断输出。入口必须运行单进程或以 `exec` 替换自身，不得遗留子进程、访问网络、持久化 PCM 或自选原件。工具摘要在装配、启动和调用前核对。部署者负责模型、传递依赖、身份、算力、文件和网络隔离；这不是恶意代码沙箱。不能把拥有凭据的脚本当作普通处理器分发。

- 先输出一行 UTF-8 JSON，含 `ready=true` 和装配时固定的 `model`。每次请求是一行 `index`、`frames` 的 JSON，紧随恰好 `2 × frames` 字节单声道有符号小端 PCM16，采样率 16 kHz。`index` 是实际发给识别进程的请求序号，跳过全零窗不占号。没有用户名、文件名、绝对时间、数据库凭据或用户令牌。
- 每次回复一行 JSON，`index` 必须对应，`status=complete` 且 `segments` 为非空数组。每项严格含 `first_frame`、`after_frame`（相对此窗）、`speaker` 和 `text`。可有模型计时等顶层诊断，不进入记录。单行上限 256 KiB。客户端关闭输入后不得有额外输出且须正常退出。
- [MOSS 入口参考](moss_worker.py) 在**独立、已核对来源的受限环境**里复用了 [昇腾引擎](https://github.com/Echo-As-Record/Echo-As-Record/blob/26563fb584af16a3d98e507a71804cced6a80e8c/modules/preprocessing/recording/runtime/ascend_engine.py#L219-L257) 和 [MOSS 生成与解析](https://github.com/Echo-As-Record/Echo-As-Record/blob/26563fb584af16a3d98e507a71804cced6a80e8c/modules/preprocessing/recording/runtime/recognize.py#L350-L395)，不调用会同时准备声纹模型的旧组合入口。它不是可直接在普通开发机运行的通用命令。需要匹配版本的 `ascend` 限权启动器、`platform_support`（旧版 `ascend_worker` 的包选择函数）、固定快照与匹配的宿主环境；不得替换线上脚本。未随仓库交付模型、受限启动器或硬件权限。

[进程隔离专项测试](tests/test_peer.py)与[真实宿主联调驱动](tests/live.py)只验证控制流程和合成协议。[以往的硬件实验](https://github.com/Echo-As-Record/Echo-As-Record/blob/64030498ccd6a8def6e8f7b94e78ba448bae4f54/modules/speech/README.md)采用不同的处理器版本，不代表本版本的时延、资源用量或识别质量。
