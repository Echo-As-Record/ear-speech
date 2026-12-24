# Ear Package 开发模板

从一个能运行的 **Processor** 开始。示例接收一份 UTF-8 短文本，输出字符数。开发者交给管理员的运行目录只有两个文件：

```text
dist/
├── package.toml    # 给 Tenon 和 Ear 读取的静态声明
└── main.py         # 可执行入口，示例仅使用 Python 标准库
```

**协议是规范，SDK 是工具，模板是示例。** 不需要 Ear SDK 或 Tenon SDK，不用导入 Core 源码，也不要求沿用 Python、目录结构或构建工具。换成 Rust、Go 或 C++ 程序时，把清单中的 `command` 改成包内入口，并实现相同的协议。

## 五分钟上手

1. 在 GitHub 点击 **Use this template → Create a new repository**，只复制默认分支即可。克隆你自己的仓库，在仓库根运行以下命令。需要 Linux、Python 3.11+ 和 GNU `env`，不需要联网、Docker、宿主或数据库。
2. 测试通过后，构建到一个**尚不存在**的目录：

```sh
python3 -ISB -m unittest discover -s tests -v
python3 -ISB tools/pack.py dist
```

3. 打开 [main.py](main.py) 顶部的 `process()`。输入 `你好，Ear`（无换行）应得到 `字符数：6`。这里计 Unicode 码点，空格、换行也计数，不按 UTF-8 字节数或视觉字符计数。脚本是宿主进程入口，**不是** `echo ... | ./main.py` 这样的文本过滤器。
4. 阅读 [package.toml](package.toml)，先替换 `example` 命名空间、包名、模块名和服务名。同步调整 `inputs`、`outputs`、业务函数及测试，重新构建到新目录。**不要直接把整份 Git 仓库交给宿主**。

有可信 Tenon 二进制时，可在独立目录检查作者包，不会启动模块：

```sh
tenon --root "$(mktemp -d)" inspect "$PWD/dist"
```

要看真实运行结果，按[本机联调](docs/testing.md)用临时 PostgreSQL、Ear Core 和 Tenon 跑完整流程。模块只处理本次获准的一份原件；不会扫描目录、请求用户令牌或连接数据库。

## 该读哪一页？

| 我想做什么 | 入口 |
|---|---|
| 理解 Package、Module、Service、身份与版本 | [清单与架构](docs/package.md) |
| 从一份原件生成零到多条记录 | [Processor 时序与错误处理](docs/processor.md) |
| 采集原始数据，或开发跨记录应用 | [Collector 与 App 的边界](docs/roles.md) |
| 独立测试、模拟失败和跑真实宿主 | [验收与排错](docs/testing.md) |
| 审阅、暂存、安装、授权、升级和卸载 | [交付手册](docs/delivery.md) |

模板的单位是 **Package**。Tenon 允许一个包内含多个模块；当前验证的 Ear 开发版只登记单模块处理器包或单模块应用包。本仓库只提供一个可执行 Processor，不假装其他角色都已接通。

## 验证基线

| 组件 | 采用的契约 |
|---|---|
| [Tenon Host](https://github.com/Echo-As-Record/tenon-host/tree/2a120cbbf22b080ad6cc1746eb320067976c1a5d) | 清单 1、进程协议 1.0 |
| [Ear Core 0.7.0](https://github.com/Echo-As-Record/Echo-As-Record/tree/50c512331008dc32a4de8eb1884d4ed712d1e2b5) | HTTP `dev0-1`，`ear.task_context` 1.1 兼容示例要求的 1.0 |
| 本示例 | `example.text_count.main` 提供 `example.count` 1.0，单次提交，最多 128 KiB |

以上是固定的开发期互操作基线，不是永久兼容承诺。当前模块是受信本机进程，Tenon 的服务许可**不是文件系统沙箱**。仅用合成材料试验，不要在真实实例上运行教学包。管理员签发的凭据不属于作者包，不能提交、公开分发或写入日志。

## 维护与许可

模板本身以 `main` 为可用起点，`dev` 用于开发；建议小步提交、先审阅再合并。派生仓库不会自动接收模板的后续修订。自动化检查见 [Package checks](.github/workflows/check.yml)。

采用 [Apache License 2.0](LICENSE)。再分发本示例或其修改版时须按许可证保留相应声明，随分发材料提供许可证副本并注明修改。上面的双文件示意只描述运行所需文件，不替代许可义务。
