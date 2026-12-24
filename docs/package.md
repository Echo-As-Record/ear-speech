# 从一个 Package 开始

[返回首页](../README.md) · [实际清单](../package.toml) · [处理流程](processor.md)

## 三种单位

| 单位 | 本例 | 谁管理什么 |
|---|---|---|
| Package | `example.text_count` | 作者交付的文件集合；安装、更新和卸载以包为单位 |
| Module | `example.text_count.main` | 启停、运行实例、配置及 Tenon 许可的单位 |
| Service | `example.count` | 一组可提供或调用的方法；消费者依赖这一契约而非对方的源码 |

`main.py` 是入口文件，`main` 是模块的局部 ID，两者并不需要同名。即使只有一个模块也不能省略局部 ID。包内的多个模块可以共用程序和资源；不要把一个 Git 仓库、一个可执行文件、一个运行实例和一个服务当成同一个身份。

Ear 为参与业务流程的模块指定一种主要角色，角色不限定模块能提供多少服务。Tenon 只关心声明、实际绑定、运行生命周期和服务许可，不替 Ear 判断用户授权。当前 Ear 登记的是**单模块包**；不要为了验证多角色而给本例直接追加第二个 `[[modules]]`。

## 改名清单

假设你的命名空间是 `garden`，新包叫 `notes`，模块叫 `counter`，服务叫 `garden.stats`：

1. 在 `[package]` 中设置 `namespace = "garden"` 和 `id = "notes"`；`[[modules]]` 下设置 `id = "counter"` 和面向用户的 `name`。完整模块 ID 变为 `garden.notes.counter`。
2. 把 `[modules.provides]` 中带引号的键与 `[modules.extensions.ear.processor]` 中的 `service` 同时改为 `garden.stats`。服务 ID 只有两段，不是模块 ID。示例从清单读取自身身份，测试也按清单找对应模块。
3. 只在修改业务时调整 `inputs` 和 `outputs`。本例只接受 `text_note`、`format=null`、`text/plain`；还要修改入口的输入防御检查、`process()` 返回值与测试断言。不要把消费的 `ear.task_context` 或提供它的 `ear.core.main` 改成自己的名字。
4. 若换语言，修改 `command` 与[装配白名单](../tools/pack.py)。首项应为包内相对程序路径，如 `./counter`，不可写裸命令、绝对路径或 `..`。后续项是独立参数，不会经过 shell 展开。确保目标平台能执行它；脚本的解释器必须在目标环境可用。
5. 重新跑[测试](testing.md)，用新目录装配和 `inspect`。改身份意味着新安装，不应静默继承旧授权。命名空间和显示名不是发布者认证。

名称每段为 1–64 个 ASCII 字符，按 `[a-z][a-z0-9]*(?:_[a-z0-9]+)*` 命名。仓库名可以有连字符，清单 ID 不可以。模板中 `example` 不是替你保留的命名空间。

## 五个版本号不要混用

| 字段 | 示例 | 语义 |
|---|---|---|
| `manifest_version` | `1` | Tenon 清单格式，整数 |
| `package.version` / `modules.version` | 各自 `"0.1.0"` | 各自显式的 SemVer；实现变化先考虑软件版本 |
| `modules.protocol` | `"1.0"` | 进程与宿主约定的确切协议版本 |
| 服务版本 | `"1.0"` | 要求相同主版本和不低于要求的次版本；`1.1` 满足 `1.0`，`2.0` 不满足 |
| `modules.extensions.ear.version` / `processor.task_protocol` | `1` / `"1.0"` | 分别是 Ear 扩展格式和任务协议；后者要与声明的必需上下文依赖一致 |

`example.count` 是 Core 主动调用的服务；`ear.task_context` 则是模块必须反向调用的服务。Core 在部署时获得补充依赖，不以此处理器 Ready 为启动条件，因此不形成两个相互等待的必要依赖。

## 什么不是规范

Python、打包脚本、源码文件名、测试框架和 CI 都可以替换。平台需要的是合规的最终目录、真实的服务行为和授权。没有要求把业务逻辑写进某个类，也不要求使用 SDK。一个包选择 SDK 后，应自己固定依赖、保留许可证并验证离线启动；不要从另一个项目的私有源码目录复制适配层。

进一步阅读：[Tenon 身份、版本与包描述](https://github.com/Echo-As-Record/tenon-host/blob/2a120cbbf22b080ad6cc1746eb320067976c1a5d/docs/architecture/model.md) · [Ear 声明与登记](https://github.com/Echo-As-Record/Echo-As-Record/blob/50c512331008dc32a4de8eb1884d4ed712d1e2b5/docs/development/processor-registration.md)。
