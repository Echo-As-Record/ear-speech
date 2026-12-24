# 软件包交付与升级

[首页](../README.md) · [隔离验收](testing.md) · [Core 交付契约](https://github.com/Echo-As-Record/Echo-As-Record/blob/64030498ccd6a8def6e8f7b94e78ba448bae4f54/docs/development/task-context.md)

## 分仓不等于换装

仓库名为 `ear-speech`，Package 仍是 `demo.speech`，Module 仍是 `demo.speech.main`。本次迁移保留 `0.3.0` 清单和运行文件，不改变业务服务 2.0、任务协议 1.0 和记录格式 `demo.speech.v1`。**既有 0.3.0 安装无需因代码仓库迁移而替换。** 版本相同并不保证不同机器上构建出的包字节相同。

## 作者与管理员分工

1. 在受信环境执行[独立装配与审批](../README.md#独立装配与审批)。作者负责核验真实入口、模型环境、解码器、运行模式和机器权限。不要把源码目录直接当作可安装包；`run`、私有固定配置、SDK 及许可证由装配器生成或收集。
2. 管理员核对来源、文件、模型类别、声明范围、运行方式和目标实例。在新的专用私有目录暂存；按独立审批值复核指纹，不要把包自报的值自动视为批准。`ear-delivery.json` 是私有凭据，不可复制到另一安装、提交或发送给他人。检查脚本来自受信源码而非待安装目录。
3. 将同一个受审成品交付给 Tenon 和 Ear。以下命令是**隔离新安装**的操作示意，不是自动部署脚本。先初始化独立 Core 测试库并安装 Core；宿主停写。`TENON` 为宿主程序，`RT` 为独立运行根，`AUTHOR`、`STAGED` 为绝对路径，`CONFIG` 为测试实例配置，`APPROVED` 为独立核对的指纹。先在 Core 的锁定环境运行：

```sh
set -eu
umask 077
: "${TENON:?}" "${RT:?}" "${AUTHOR:?}" "${STAGED:?}" "${CONFIG:?}"
uv run --locked python app_deploy.py stage-processor "$AUTHOR" "$STAGED"
"$TENON" --root "$RT" inspect "$STAGED"
```

切回声音仓库的受信源码环境，确认名称、运行模式和指纹：

```sh
: "${APPROVED:?}"
checked=$(uv run --locked python -B build_package.py check "$STAGED" --staged)
test "$checked" = "$APPROVED"
```

仅在检查成功且管理员明确批准后，回到 Core 环境：

```sh
"$TENON" --root "$RT" install "$STAGED" --approve
uv run --locked python app_deploy.py register-processor "$STAGED" \
  --config "$CONFIG" --expected-fingerprint "$APPROVED" --approve
uv run --locked python app_deploy.py requirements --config "$CONFIG"
```

`requirements` 导出所有已登记可执行处理器和应用的补充需求。核对全部输出，保留其他部署依赖，审阅完成再用 `set-requires ear.core.main` 整份设置。分别检查 Core 提供、模块消费 `ear.task_context`，以及模块提供、Core 消费 `demo.speech` 的四项许可。启用并重启后先核对实例、目录和实际绑定，再由用户决定是否启用。首传前没有授权的材料不会补扫。完整临时示例见[联调驱动](../tests/live.py)。

## 旧安装与回退

- 0.1.0 的旧开关需要管理员执行 `upgrade-builtin`。0.2.0 已登记成品可以继续使用原证明；实际升级使用 `register-processor --previous`。均须传原 `app_revision`、新成品指纹和审批参数。不要把用户的 `policy_revision` 当成交付修订。
- 更新前停止新收件，完成或由原用户明确取消排队和在途任务，成套备份数据库、原件、运行根和旧成品。不能扩大原授权或在单次、短驻留、测试模式之间静默转换。按宿主更新约定切换程序，重新核对实际授权、补充依赖与历史记录。安装、登记、许可不是一个跨系统事务。结果不明先停止并对账，不自动重放或覆盖。
- 卸载、重装、清除私有数据分别确认影响范围。不直接修改数据库或复用旧凭据，不因卸载处分 Core 原件和记录。不得将新登记库交给不理解新字段的旧版 Core。需要回退时先保全后续写入，再使用经过演练的匹配备份。

## 发布物边界

只把受审源码及许可材料作为公共内容。运行包内的程序路径、`peer.json`、`decoder.json` 和证明文件属于本机私有材料；不上传 CI 制品。模型、硬件启动器、识别引擎与系统依赖均由部署者另行取得授权。再分发 SDK 或受限解码器时请保留对应的许可证、源归档和重建说明，详见 [NOTICE](../NOTICE)。
