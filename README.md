# Ear Speech · 短录音转写处理器

一个 [Ear Package](https://github.com/Echo-As-Record/ear-package-template)，输入是一份录音，输出是零至多条可追溯的 `speech` 记录。**开发和测试不需要模型或真实录音；实际转写需要管理员另行提供受信的识别程序与模型环境。** 本仓库不提供一键部署、权重或远程推理服务。

| 项目 | 约定 |
|---|---|
| Package / Module | `demo.speech` / `demo.speech.main`，版本 0.5.0，保留原模块身份 |
| 入口与清单 | [tenon_speech.py](tenon_speech.py) · [package.toml](package.toml) |
| 支持范围 | 单音轨 AAC-LC M4A/MP4 或 PCM16 WAV，16–48 kHz、单/双声道，1–60 秒，最大 128 MiB 且不超过实例上限 |
| 服务与记录 | 提供 `ear.processor` 2.0，必需 `ear.task_context` 3.0；格式 `demo.speech.v1`，证据 `inferred` |
| 联调依赖 | Ear Core 0.11.0，发布前核对 [CI 固定提交](.github/workflows/check.yml) · [Tenon Host 与 SDK](https://github.com/Echo-As-Record/tenon-host/commit/f219643ad5ac42f9b418a0eafac7bf1f1f4b4157) |

## 下一版声音包：协议草案，尚未交付

本页其余部分描述 **0.5.0 短录音原型**，不是下述目标的实现。一个包按两个独立处理器规划。首期只装配环境音处理器，后续另加纯 ASR；不包含采集器、App 或供其他模块使用的推理服务。两者按各自的 Module ID 独立启用和授权，分别从 Core 读取获准的同一份原件，不互相依赖。目标包为 `ear.audio`。

**开发进度**：[环境音业务逻辑](modules/ambient/processor.py)已能用合成模型分数完成逐窗检测和候选生成，见[离线验收](docs/testing.md#环境音契约样例)。当前装配的仍是转写原型，尚未接入 PANNs、环境音宿主入口和独立装配。

| 阶段 | 模块 | 产出与边界 |
|---|---|---|
| 首期 | `ear.audio.ambient` | 环境声音事件，不生成转写、声纹或说话人标签。即使未安装语音模型也须独立构建、启动和运行。 |
| 后续 | `ear.audio.asr` | 纯 ASR：带起止时间的文本和模型来源。模型接口、记录与配置均不含说话人信息，连窗口内匿名编号也不生成。使用新格式，不把旧 `speaker` 设为空或填占位值。 |

`demo.speech.main` 属于原型包 `demo.speech`，不是 `ear.audio` 的旧版本。新包须独立安装并让用户重新确认，不自动接管授权、历史任务或私有数据。保留历史格式 `demo.speech.v1`，纯 ASR 用新格式，不能改写历史定义。

### 环境音接入约定

- **使用通用任务协议。** 由 Core 交付原件元数据和本次设置快照。只处理当前获准原件，单次开流，逐条输出，最终核验输入并整批发布。依赖与本页相同的服务版本，使用公开契约，不导入 Core。
- **用户设置。** `threshold` 默认 0.5，`minimum_duration_ms` 默认 200；`category_filter` 至少包含 `all`（不额外过滤类别）与 `exclude_speech`（按固定分类表 ID 精确排除 `Speech`）。两种模式都执行阈值及时长过滤。只去掉命中的标签，不删除同时间段的其他事件，不递归排除子类，不裁剪录音。两种模式均不做说话人分析或生成个人标识。
- **模型生命周期。** 一份录音内的多个窗口复用一次加载，任务结束回收。跨任务常驻列入后续评估，不是本期功能。
- **每个处理器对一份录音独立处理。** 首期目标覆盖客户端 5、15、30 分钟的完整录音，不能沿用旧转写两窗上限。以 30 秒为窗口，按采样位置逐窗处理，保留全局时间坐标；计算窗不是记录。每个窗口独立检测和过滤，不跨窗合并，不保留上一窗的事件状态。不同类别允许重叠；同类事件在相邻两窗都达标时分别输出，两侧都不足阈值时允许漏检。时间范围左闭右开，裁到原件实际末帧，不使用补零时间。
- **算法基线。** 只复用旧 [AmbientModel](https://github.com/Echo-As-Record/Echo-As-Record/blob/26563fb584af16a3d98e507a71804cced6a80e8c/modules/preprocessing/recording/runtime/recognize.py#L212-L258) 和[独立环境音路径](https://github.com/Echo-As-Record/Echo-As-Record/blob/26563fb584af16a3d98e507a71804cced6a80e8c/modules/preprocessing/recording/runtime/recognize.py#L709-L716)，不调用旧组合引擎。本地 CPU FP32，16 kHz 单声道 PCM16 重采样至 32 kHz，使用 PANNs `Cnn14_DecisionLevelMax`、[固定权重和 AudioSet 527 类表](https://github.com/Echo-As-Record/Echo-As-Record/blob/26563fb584af16a3d98e507a71804cced6a80e8c/modules/preprocessing/recording/runtime/assets.json#L104-L115)。旧基线为逐类 10 ms 帧、分数 ≥ 0.5、连续 ≥ 20 帧。事件保存原始类别 ID、标签、时间、模型来源和该连续区段内的最高分数。
- **完成条件。** 识别成功但没有可发布事件，核验原件后成功零条。逐条交付，不能截断候选谎报成功。损坏或不支持的输入走 `reject`；模型失败、缺窗和结果超限不能发布部分事件。账号撤权只阻止新尝试，已领取者可完成；失联时终止，不自行补扫。

见[候选描述与事件样例](docs/testing.md#环境音契约样例)和[独立开发前的验收条件](docs/testing.md#下一版交接条件)。

## 先运行独立测试

Linux、非 root、Python 3.14、uv 0.13.6、可执行的临时目录。初次同步需要访问公开 SDK 依赖。无需克隆 Ear、安装数据库或准备模型。

```sh
uv sync --locked --no-dev
uv run --no-sync python -B -m unittest -v
```

[完整测试与 CI](docs/testing.md) · [构建、审批与升级](docs/delivery.md) · [来源和许可](NOTICE) · [Apache-2.0](LICENSE)

## 服务和任务

[清单](package.toml)只声明 Tenon 服务关系。Core 在发现获准绑定后调用 `ear.processor.describe({})`，由[记录契约](speech_contract.py)返回 `inputs`、`outputs` 和 `formats`。声明仍只匹配无格式的 MP4 或 WAV 音频；`demo.speech.v1` 的定义和 `{text}` 模板不变。名称、身份和软件版本来自宿主绑定。可见不等于获权：本人确认允许的输入后才可处理。没有补扫、自动重试、远程推理或跨任务复用模型进程。

- `start({handle,input})` 直接交付本次句柄；`input` 仅含类型、格式、媒体类型、起止时间、时区、字节数。模块回复 `{"accepted":true}` 后再独立读取和提交。没有账号、采集设备、路径或个人访问令牌。后续操作只用于本次句柄。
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
2. 模块通过一次 `open({handle})` 获取整份原件的单次连接，核对声明大小，顺序分块写入匿名临时文件、增量计算摘要并确认 EOF；断流不续读。随后[解码](audio_decoder.py)为 16 kHz 单声道 PCM16。解码和识别阶段监听宿主换绑通知，不向 Core 轮询。模块核对实际帧数、时差和窗口顺序，最多两窗、每窗 30 秒，临时保留的 PCM 合计最多 1,920,000 字节。`voiced` 在内部只表示 PCM **不是全零**，不是语音活动检测。全零窗跳过模型；非全零窗必须有非空完整结果，返回空或 partial 时整批失败。模型可能漏词、漏句或误判边界，协议完整不保证内容正确。
3. [识别对端](speech_peer.py) 由管理员提供可信的独立可执行入口。每次进入识别都启动新进程，即使连续任务属于同一账号。两窗可共享当次加载，返回候选前必须正常退出。启动和每窗各限 60 秒，正常退出 8 秒。模块对读取、解码阶段设 45 秒停滞上限，模型阶段为 75 秒；只有接收原件字节、开始识别和有序窗口才重置本地时限。Core 的 30 分钟总期限不能续期。用户撤权只阻止新尝试，已领取者仍可完成；换绑、停机或本地超时则回收子进程。
4. [记录契约](speech_contract.py) 按原件 16 kHz 帧坐标换算开始和结束 UTC 时间。`data.window` 从零开始，`first_frame` 含、`after_frame` 不含，`speaker` 只在同一批次的**同一窗口内**有意义；不同窗口的 `S01` 不能用来认定同一个人。允许真实重叠发言，拒绝逆序、重复边界及同说话人重复条目。`model` 是模型实施标记，不是生产者模块版本。转写为 `type=speech`、`format=demo.speech.v1`、`evidence=inferred`，用户修改后按现行协议标为 `user_stated`。
5. 最多 100 条、候选 JSON 合计 256 KiB，每条正文最多 16,384 字符且不超过 64 KiB。模块逐窗校验，提交前按原件时钟和模型重建整批候选并核对窗口覆盖。每次 `emit({handle,record})` 只交一条并等待 `received:true`，回执不明不重发、不补成功。`complete({handle,size,sha256})` 一次核验原件并封存；接受回执不等于已提交。Core 按已准入的描述和本次执行资格复核，将来源与全部记录在一个事务中提交。缺窗、部分回复、超限、对端异常退出都不能发布前面已成功的片段。不自动补扫、不自动重放、不静默切换模型。

## 单次识别子进程契约

仅受信任的本地标准流适配。启动仅传可执行路径，工作目录为 Tenon 实例私有运行目录，清空环境、关闭额外 FD、丢弃诊断输出。入口必须运行单进程或以 `exec` 替换自身，不得遗留子进程、访问网络、持久化 PCM 或自选原件。工具摘要在装配、启动和调用前核对。部署者负责模型、传递依赖、身份、算力、文件和网络隔离；这不是恶意代码沙箱。不能把拥有凭据的脚本当作普通处理器分发。

- 先输出一行 UTF-8 JSON，含 `ready=true` 和装配时固定的 `model`。每次请求是一行 `index`、`frames` 的 JSON，紧随恰好 `2 × frames` 字节单声道有符号小端 PCM16，采样率 16 kHz。`index` 是实际发给识别进程的请求序号，跳过全零窗不占号。没有用户名、文件名、绝对时间、数据库凭据或用户令牌。
- 每次回复一行 JSON，`index` 必须对应，`status=complete` 且 `segments` 为非空数组。每项严格含 `first_frame`、`after_frame`（相对此窗）、`speaker` 和 `text`。可有模型计时等顶层诊断，不进入记录。单行上限 256 KiB。客户端关闭输入后不得有额外输出且须正常退出。
- [MOSS 入口参考](moss_worker.py) 在**独立、已核对来源的受限环境**里复用了 [昇腾引擎](https://github.com/Echo-As-Record/Echo-As-Record/blob/26563fb584af16a3d98e507a71804cced6a80e8c/modules/preprocessing/recording/runtime/ascend_engine.py#L219-L257) 和 [MOSS 生成与解析](https://github.com/Echo-As-Record/Echo-As-Record/blob/26563fb584af16a3d98e507a71804cced6a80e8c/modules/preprocessing/recording/runtime/recognize.py#L350-L395)，不调用会同时准备声纹模型的旧组合入口。它不是可直接在普通开发机运行的通用命令。需要匹配版本的 `ascend` 限权启动器、`platform_support`（旧版 `ascend_worker` 的包选择函数）、固定快照与匹配的宿主环境；不得替换线上脚本。未随仓库交付模型、受限启动器或硬件权限。

[进程隔离专项测试](tests/test_peer.py)与[真实宿主联调驱动](tests/live.py)只验证控制流程和合成协议。[以往的硬件实验](https://github.com/Echo-As-Record/Echo-As-Record/blob/64030498ccd6a8def6e8f7b94e78ba448bae4f54/modules/speech/README.md)采用不同的处理器版本，不代表本版本的时延、资源用量或识别质量。
