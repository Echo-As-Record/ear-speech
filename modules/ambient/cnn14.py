"""Cnn14_DecisionLevelMax 的只读前向路径，参数名与固定 PANNs 检查点一致。

训练时的 STFT 卷积核和 Mel 滤波器也在权重中。直接使用它们，不在推理端
重新构造滤波器，不导入会联网获取标签的 panns_inference 包入口。
"""

from typing import Any


def framewise(torch: Any, weights: dict[str, Any], waveform: Any) -> Any:
    ops = torch.nn.functional

    def norm(x: Any, key: str) -> Any:
        return ops.batch_norm(
            x,
            weights[key + ".running_mean"],
            weights[key + ".running_var"],
            weights[key + ".weight"],
            weights[key + ".bias"],
            training=False,
        )

    # 32 kHz，1024 点居中 STFT，步长 320 个采样点。
    audio = ops.pad(waveform[None, None, :], (512, 512), mode="reflect")
    stft = "spectrogram_extractor.stft."
    real = ops.conv1d(audio, weights[stft + "conv_real.weight"], stride=320)
    imag = ops.conv1d(audio, weights[stft + "conv_imag.weight"], stride=320)
    power = (real.square() + imag.square()).transpose(1, 2)
    mel = power @ weights["logmel_extractor.melW"]
    logmel = 10 * torch.log10(mel.clamp_min(1e-10))
    x = norm(logmel.unsqueeze(1).transpose(1, 3), "bn0").transpose(1, 3)
    steps = x.shape[2]

    for block in range(1, 7):
        for layer in (1, 2):
            prefix = f"conv_block{block}."
            kernel = weights[f"{prefix}conv{layer}.weight"]
            x = ops.relu(norm(ops.conv2d(x, kernel, padding=1), f"{prefix}bn{layer}"))
        if block < 6:
            x = ops.avg_pool2d(x, 2)

    x = x.mean(dim=3)
    x = ops.max_pool1d(x, 3, 1, 1) + ops.avg_pool1d(x, 3, 1, 1)
    x = ops.relu(
        ops.linear(x.transpose(1, 2), weights["fc1.weight"], weights["fc1.bias"])
    )
    logits = ops.linear(x, weights["fc_audioset.weight"], weights["fc_audioset.bias"])
    # 原模型以最近邻恢复 10 ms 网格，末尾不足一个池化块时沿用最后一个分数。
    scores = torch.sigmoid(logits[0]).repeat_interleave(32, dim=0)
    return torch.cat((scores, scores[-1:].expand(steps - len(scores), -1)))
