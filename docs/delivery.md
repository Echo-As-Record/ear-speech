# 软件包交付与升级

[首页](../README.md) · [隔离验收](testing.md) · [Tenon 审批规则](https://github.com/Echo-As-Record/tenon-host/blob/f219643ad5ac42f9b418a0eafac7bf1f1f4b4157/docs/architecture/management.md)

## 接入条件

`demo.speech.main` 0.4.0 只提供 `ear.processor` 1.0，必须绑定 `ear.core.main` 的 `ear.task_context` 2.0。旧版 Core 不能用这组服务。模块身份、输入范围、记录格式 `demo.speech.v1` 与模板不变；运行时通过 `describe({})` 提供完整契约，Core 不需要读取本包或另行登记。用户授权和 Tenon 服务许可是两件事。

## 装配、核对与安装

1. 在受信源码环境执行[独立装配与审批](../README.md#独立装配与审批)。审核实际识别入口、模型环境、受限解码器和机器权限。不要直接交付源码目录。`run`、私有工具配置、SDK 及许可证由装配器生成或收集。装配时的解释器路径必须继续可用。
2. 下例只针对宿主已停止、已准备兼容 Core 的隔离新实例。`TENON`、`RT`、`PACKAGE` 分别是宿主程序、独立运行根及本机成品的绝对路径。检查脚本来自受信源码，而不是待安装目录。

```sh
set -eu
umask 077
: "${TENON:?}" "${RT:?}" "${PACKAGE:?}"
uv run --locked python -B build_package.py check "$PACKAGE"
"$TENON" --root "$RT" inspect "$PACKAGE"
```

3. 核对来源、文件内容、外部程序、显示名称、服务关系与目标实例。独立留存获批的完整 `sha256-v1:…` 值（不含 `fingerprint=`）。不要把安装时刚计算的结果自动当作批准。确认后用该值绑定安装：

```sh
: "${APPROVED:?请先独立核对并批准整包指纹}"
"$TENON" --root "$RT" install "$PACKAGE" --approve --expected-fingerprint "$APPROVED"
```

4. 按管理员批准范围分别授予四项许可。下例假定 Core 已完成配置并允许启用；请勿向未审查的提供者或消费者授予许可。

```sh
"$TENON" --root "$RT" grant ear.core.main provide ear.task_context
"$TENON" --root "$RT" grant demo.speech.main consume ear.task_context
"$TENON" --root "$RT" grant demo.speech.main provide ear.processor
"$TENON" --root "$RT" grant ear.core.main consume ear.processor
"$TENON" --root "$RT" enable ear.core.main
"$TENON" --root "$RT" enable demo.speech.main
```

5. 启动后核对 `/info` 的实例身份及 API 版本。Tenon 的 Ready 不能代替 Core 准入。登录后通过 `GET /api/dev0-2/modules` 查看已准入的在线处理器。首次授权须由用户确认输入范围；本人在 `GET /api/dev0-2/users/me/module-grants` 中也能查看和撤销离线项。未授权时已经收到的材料不会补扫。完整临时示例见[联调驱动](../tests/live.py)。

## 升级和回退

- 这不是对旧部署的原地升级脚本。切换前停止收件，核实没有在途任务，成套备份数据库、原件、运行根、外部工具和旧成品。按配套 Core 与宿主的迁移方案处理原有身份和授权，不得用新声明推断旧授权；确认更严格的录音时间要求适用于目标设备。
- 禁止把识别程序静默换成测试替身，也不能以换装扩大授权。程序、许可和数据不在一个跨系统事务中；结果不明时停止并核对，不能自行重放任务。卸载、重装、清除私有数据分别确认。回退前保全后续写入并使用经过演练的匹配备份。
- 宿主指纹覆盖安装包，不覆盖外部解释器、解码器、识别程序、模型或传递依赖。模块会复核工具入口的摘要，不能替代对运行环境的保护。不要在测试或运行时改写受信入口。

## 发布物边界

只把受审源码及许可材料作为公共内容。运行包内的程序路径、`peer.json`、`decoder.json` 属于本机私有材料；不上传 CI 制品。模型、硬件启动器、识别引擎与系统依赖均由部署者另行取得授权。再分发 SDK 或受限解码器时请保留对应的许可证、源归档和重建说明，详见 [NOTICE](../NOTICE)。
