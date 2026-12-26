# Ear Speech · 声音处理器

当前开发环境音模块 `ear.audio.ambient`：输入一份录音，输出零到多条带时间范围的声音事件。**现在可以离线验证解码和事件检测，尚不能安装到 Tenon，也未接入真实模型。**

## 从这里开始

在非 root Linux 环境中使用 Python 3.14，单元测试只需标准库和可执行的 `/var/tmp`：

```sh
python3.14 -BS -m unittest -v
```

| 位置 | 内容 |
|---|---|
| [环境音处理](modules/ambient/processor.py) · [能力描述](modules/ambient/description.json) | 个人设置、逐窗事件检测、候选记录 |
| [原件流](modules/ambient/source.py) · [解码](modules/ambient/decoder.py) | 单次接收、长度与摘要核验、AAC-LC / PCM16 WAV 转单声道 PCM |
| [合成向量](tests/ambient.vectors.json) · [业务测试](tests/test_ambient.py) | 对照事件类别、时间、峰值和失败边界 |
| [构建工具](tools/build_decoder.py) · [验收说明](docs/testing.md) | 构建受限解码器，验证合成录音到候选记录的链路 |

## 一条事件如何产生

每份录音只开启一次模型会话。按 16 kHz 采样位置每 30 秒切一窗，末窗只算实际时长。每类每 10 ms 一个分数，连续达标且达到最短时长才保留，记录区段峰值。不同类别可以重叠；相邻窗口独立判断，不跨窗合并，边界两侧都过短时不产生事件。

默认阈值 `0.5`，最短 `200 ms`。`all` 保留所有达标类别，`exclude_speech` 只排除 AudioSet 的 `Speech`（`/m/09x0r`），不去掉同时发生的其他事件。结果使用 `ear_audio.ambient.v1`，证据为 `inferred`。无命中返回空列表；缺窗、模型故障或超限时不返回部分候选。

## 包与身份

按 [Ear Package 模板](https://github.com/Echo-As-Record/ear-package-template/tree/1dc0d49703f33da09ede2912b5fcf32066ef48de)组织。接入宿主时再添加一份根清单和模块入口。后续纯 ASR 是同包独立模块 `ear.audio.asr`，单独授权、单独读原件，不做说话人识别或编号，不提供通用推理服务。

[旧转写原型](https://github.com/Echo-As-Record/ear-speech/tree/54002f71ac6778d69c39b505f81f53603e4aa8cb)已从当前源码移除。新包不继承 `demo.speech.main` 的授权、任务或私有数据，不改写历史格式 `demo.speech.v1`。

[来源与再分发](NOTICE) · [Apache-2.0](LICENSE)
