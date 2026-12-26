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
- [受限解码](../tests/test_decoder.py)：容器、采样时钟、只读输入、进程限制、超时与取消回收。
- [事件检测](../tests/test_ambient.py)：将[向量](../tests/ambient.vectors.json)中的 `runs` 按 `[类别 ID, 起帧, 终帧不含, 分数]` 展开为 10 ms 分数，与 `expected_ms` 的毫秒区间和峰值对照。另验 5/15/30 分钟覆盖、设置快照、末窗失败和 4096 条 / 8 MiB 限额。

## 真实解码，合成分数

需要 GCC、Make、binutils 和支持 AAC 编码的 FFmpeg。系统 FFmpeg 只用于生成合成输入；实际解码使用[构建工具](../tools/build_decoder.py)校验源码并构建的静态程序，只开放 `fd` 和 `pipe`。已有 FFmpeg 7.1.6 和 musl 1.2.6 源码归档时可给构建命令追加 `--sources 目录`。

```sh
work=$(mktemp -d)
python3.14 -IB tools/build_decoder.py --output "$work/decoder"
python3.14 -BS -m tests.audio --decoder-bin "$work/decoder/bin" --encoder "$(command -v ffmpeg)"
```

[验收脚本](../tests/audio.py)检查 WAV、AAC、单双声道、重采样、损坏输入和多音轨拒绝。解码成功后，直接将匿名 PCM 文件交给环境音处理器，验证 60.25 秒录音的 250 ms 尾窗和 30 分钟录音的 60 窗。`--quick` 跳过长录音。用完核对并清理本次临时目录。

## 尚待接入

- **模型**：参考 [PANNs 独立路径](https://github.com/Echo-As-Record/Echo-As-Record/blob/26563fb584af16a3d98e507a71804cced6a80e8c/modules/preprocessing/recording/runtime/recognize.py#L212-L258)，核实 [Cnn14_DecisionLevelMax 权重和 AudioSet 527 类表](https://github.com/Echo-As-Record/Echo-As-Record/blob/26563fb584af16a3d98e507a71804cced6a80e8c/modules/preprocessing/recording/runtime/assets.json#L104-L115)。基线为本地 CPU FP32，16 kHz 重采样到 32 kHz。只返回覆盖实际采样的分数。合成结果不能证明识别质量或性能。
- **宿主**：按 [Core 任务协议](https://github.com/Echo-As-Record/Echo-As-Record/blob/2932cb316a3a4157d30d8066cd13e9b9d059af41/docs/development/live-tasks.md)接入 `ear.processor` 2.0 和 `ear.task_context` 3.0。在隔离实例验证授权、重传、领取时的设置快照、逐条暂存和整批发布。撤权阻止新尝试；失联、后窗失败或回执未知不能补发成功。真实推理、私人材料及部署另行授权。
