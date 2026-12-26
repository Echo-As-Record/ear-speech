# Ear Speech · 声音处理器

`ear.audio.ambient` 是一个 Tenon 处理器。Ear Core 交付一份已授权的录音，模块在本地完成受限解码和 PANNs CPU 推理，返回零到多条环境音事件。已支持[装配与隔离联调](docs/testing.md#装配与宿主验收)；首版目标是 Linux ARM64，x86_64 开发机验收不代表 ARM64 已验证。

## 从这里开始

在非 root Linux 环境中使用 Python 3.14，单元测试只需标准库和可执行的 `/var/tmp`：

```sh
python3.14 -BS -m unittest -v
```

| 位置 | 内容 |
|---|---|
| [包清单](package.toml) · [模块入口](modules/ambient/main.py) | `ear.processor` 2.0 的 `describe`、`start` 与 `ear.task_context` 3.0 回调 |
| [推理进程](modules/ambient/worker.py) · [PANNs](modules/ambient/panns.py) · [前向计算](modules/ambient/cnn14.py) | 每次任务独立加载权重，见[真实模型验收](docs/testing.md#真实-panns-推理) |
| [环境音处理](modules/ambient/processor.py) · [能力描述](modules/ambient/description.json) | 个人设置、逐窗事件检测、候选记录 |
| [原件流](modules/ambient/source.py) · [解码](modules/ambient/decoder.py) | 单次接收、长度与摘要核验、AAC-LC / PCM16 WAV 转单声道 PCM |
| [合成向量](tests/ambient.vectors.json) · [业务测试](tests/test_ambient.py) | 对照事件类别、时间、峰值和失败边界 |
| [构建工具](tools/build_decoder.py) · [验收说明](docs/testing.md) | 构建受限解码器，验证合成录音到候选记录的链路 |

## 录音时间怎么处理

受限 FFprobe 读取单音轨信息，FFmpeg 解码为 16 kHz 单声道 PCM16。支持 16–48 kHz 单/双声道 AAC-LC（M4A/MP4）和 PCM16 WAV。输入最多 128 MiB，有效录音为 1 秒至 31 分钟。

去除已核实的 AAC 编码填充后，录音时长与原件声明时长相差 **不超过 100 ms** 时取较短者：多出的尾部在分窗前裁掉，缺少的部分不补零。超过容差、时间轴中断或解码不完整均拒绝。容差是模块内部常量，不是用户设置。

## 一条事件如何产生

每份录音只加载一次 `Cnn14_DecisionLevelMax`，任务结束释放权重引用。按 16 kHz 采样位置每 30 秒切一窗，窗内重采样至 32 kHz，使用 CPU FP32 推理。不足 320 ms 的尾窗只在模型内部补足计算长度，不延长事件。

AudioSet 527 类各自按 10 ms 网格过滤。模型将较粗的预测做最近邻插值，网格间隔不代表能独立分辨每个 10 ms。连续达标且达到最短时长才保留，记录区段峰值。不同类别可以重叠；相邻窗口独立判断，不跨窗合并，边界两侧都过短时不产生事件。

默认阈值 `0.5`，最短 `200 ms`。`all` 保留所有达标类别，`exclude_speech` 只排除 AudioSet 的 `Speech`（`/m/09x0r`），不去掉同时发生的其他事件。结果使用 `ear_audio.ambient.v1`，证据为 `inferred`。无命中返回空列表；缺窗、模型故障或超限时不返回部分候选。

## 包与身份

按 [Ear Package 模板](https://github.com/Echo-As-Record/ear-package-template/tree/1dc0d49703f33da09ede2912b5fcf32066ef48de)组织。[装配工具](tools/pack.py)将便携 Python、SDK、推理依赖、权重、类别表和解码器装入同一个包。只安装受审成品，不安装源码目录。后续纯 ASR 使用独立身份 `ear.audio.asr`，单独授权、单独读原件，不做说话人识别或编号，不提供通用推理服务。

模块只接受 `ear.core.main` 的调用。确认接手后按本次设置快照处理，原件只读一次。候选逐条等待回执，最后由 Core 核验原件长度和 SHA-256 并整批发布。撤权不打断已领取任务；宿主停机或绑定丢失则取消本次工作。输入不适用走 `reject`，运行故障走 `fail`，未知终态不重发。

[旧转写原型](https://github.com/Echo-As-Record/ear-speech/tree/54002f71ac6778d69c39b505f81f53603e4aa8cb)已从当前源码移除。新包不继承 `demo.speech.main` 的授权、任务或私有数据，不改写历史格式 `demo.speech.v1`。

[来源与再分发](NOTICE) · [Apache-2.0](LICENSE)
