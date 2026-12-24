# 从作者包到可运行模块

[返回首页](../README.md) · [清单说明](package.md) · [自动化验收](testing.md)

首次体验请优先跑自动化验收。以下是供作者和管理员对照的**手工检查表**，不是生产部署脚本。假定已有专用、停写的隔离环境，Core 已安装并配置到该测试实例。示例路径是占位符。只操作本人有权管理的环境。

## 作者：交付代码，不交付授权

```sh
python3 -ISB tools/pack.py dist
tenon --root "$TEST_ROOT" inspect "$PWD/dist"
```

[装配工具](../tools/pack.py)只复制清单和入口，拒绝已有输出目录。运行时需要 Linux、可用的 Python 3.11+ 和 GNU `env`。若改成原生程序，应明确支持的 OS、CPU 架构、外部库和数据目录。发布时另附对应许可证、源码修订、版本、变更说明、检查方法及可信校验值。不要打入 Git 元数据、虚拟环境、开发配置、个人样本、访问令牌或本地测试根。

`inspect` 仅检查包，不授予权限，也不代表可以访问数据。操作者应独立核对所有程序及其依赖，不能仅凭显示名、目录名或包内自报的摘要建立信任。

## 管理员：区分安装、登记、许可和用户启用

以下命令从**已验证的 Ear Server 源码根目录**执行，使用它的 Python 环境。设置 `TEST_ROOT` 为测试用 Tenon 根目录、`AUTHOR` 为作者包绝对路径、`STAGED` 为尚不存在的私有目录、`CONFIG` 为同一隔离实例的 Core 配置，`CANDIDATE` 指向一份新的依赖文件。如已改名，同步替换所有示例身份。

```sh
set -eu
umask 077
: "${TEST_ROOT:?}" "${AUTHOR:?}" "${STAGED:?}" "${CONFIG:?}" "${CANDIDATE:?}"
test ! -e "$CANDIDATE"
uv run --locked python app_deploy.py stage-processor "$AUTHOR" "$STAGED"
tenon --root "$TEST_ROOT" inspect "$STAGED"
tenon --root "$TEST_ROOT" install "$STAGED" --approve
uv run --locked python app_deploy.py register-processor "$STAGED" --config "$CONFIG" --approve
uv run --locked python app_deploy.py requirements --config "$CONFIG" > "$CANDIDATE"
```

`stage-processor` 会额外生成 `ear-delivery.json`。只在私有目录保管它；不要将其加入仓库、发布附件或日志，不要改动已经暂存的成品。Tenon 和 Core 必须使用**同一份**暂存副本。记录登记命令返回的安装 ID 和交付修订。本例采用基础凭据，不涉及某个特定 SDK 或模型。

**先停下来审阅**导出的补充依赖：`set-requires` 是整份替换，可能还涉及其他处理器和应用。仅在审核通过后继续：

```sh
tenon --root "$TEST_ROOT" set-requires ear.core.main "$CANDIDATE"
tenon --root "$TEST_ROOT" grant ear.core.main provide ear.task_context
tenon --root "$TEST_ROOT" grant example.text_count.main consume ear.task_context
tenon --root "$TEST_ROOT" grant example.text_count.main provide example.count
tenon --root "$TEST_ROOT" grant ear.core.main consume example.count
tenon --root "$TEST_ROOT" enable ear.core.main
tenon --root "$TEST_ROOT" enable example.text_count.main
tenon --root "$TEST_ROOT" run
```

Core 启动时读取已登记快照。确认两个模块均 Ready、服务版本匹配，再用合成账号查询 `GET /api/dev0-1/modules`。若用户同意完整输入范围，使用目录返回的 `installation_id` 和本人最新 `policy_revision` 更新本人开关：

```http
PUT /api/dev0-1/modules/{installation_id}/access
```

```json
{"base_policy_revision":"替换为最新修订","enabled":true,"granted_permissions":[],"granted_scope_ids":[]}
```

模块启用、宿主调用许可、用户授权和服务当前可用是四个不同条件。用户只授权此后首次收到的匹配原件，不会补扫历史。用户令牌只存在于客户端与 Core 之间。

## 变更和回退

- **升级**：停止新写入，等队列和正在执行的任务结束，备份并核对恢复路径。检查新包版本、服务兼容、声明和私有数据兼容性，重新暂存，按宿主升级流程切换。连续升级使用 `register-processor --previous <当前 app_revision>`；不能用用户策略修订替代。重新导出并审阅依赖。新增输入范围必须另获用户确认，不能借升级自动扩权。
- **停用**：区分用户停用与宿主停用。用户停用会取消其排队及在途资格，不删除历史记录；宿主停用影响运行状态及依赖者，不代表删除用户数据。
- **撤下与卸载**：先告知所有受影响账号并获得确认。Ear 目录撤下与 Tenon 卸载是不同操作；先明确旧队列、权限和私有文件的处理策略。不能按一个模块的意愿删除同包其他模块的状态。重装使用新身份，不继承旧授权。
- **失败**：这些步骤不是跨系统原子事务。一旦失败，停下并核对实际程序、安装 ID、交付修订、授权、依赖和任务状态。不重放未知结果，不强制覆盖。回退只使用相互匹配且已验证可恢复的一套备份，保护更新后产生的资料。

参考：[Tenon 安装管理](https://github.com/Echo-As-Record/tenon-host/blob/2a120cbbf22b080ad6cc1746eb320067976c1a5d/docs/architecture/management.md) · [Ear 静态登记](https://github.com/Echo-As-Record/Echo-As-Record/blob/50c512331008dc32a4de8eb1884d4ed712d1e2b5/docs/development/processor-registration.md)。
