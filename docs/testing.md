# 从本地测试到真实宿主

[返回首页](../README.md) · [发布前检查](delivery.md)

## 1. 离线测试：无需 SDK 和数据库

Linux 上使用 Python 3.11 或更新版本。`env -S python3 -ISB` 需要能找到兼容的系统解释器；宿主清空环境后不一定能找到你当前虚拟环境中的 Python。换平台或解释器时请适配入口。

```sh
python3 -ISB -m unittest discover -s tests -v
```

[离线测试](../tests/test_package.py)在临时目录装配包，启动真正的示例子进程，使用模拟的 Tenon 消息及本机 Unix 套接字验证：

- 白名单、可执行权限、不覆盖、缺少暂存凭据不能运行；
- 初始化、反向调用的父请求、接手后再计算、输入窗口和摘要；
- 文本计数、空输入、非法编码、超限拒绝；
- 错误调用方、额外来源参数、换绑时拒绝旧任务和停机取消。

它不证明 Core 已经发布记录。首轮开发建议先改 `process()`，同步修改清单与测试期望，再做实际联调。

## 2. 端到端测试：本机临时实例

只在可信 Linux 主机上、用**非 root** 账号执行。需要 Git、Docker、Rust 1.91.1 或兼容工具链、uv 和 Python 3.14。Docker 需要可用的本机引擎及 `postgres:17-alpine`。这组依赖属于完整测试平台，不属于双文件模块。请先审阅固定修订的程序和脚本，勿在生产主机验证不受信的包。

下面从模板仓库根开始，在新建的工作目录准备依赖。源码副本和构建产物由你保留，便于后续复验；不要把它们提交到自己的模块仓库。`live.py` 内部另建一次性数据库和运行根并自动清理。

```sh
set -eu
work=$(mktemp -d)
printf '工具目录：%s\n' "$work"
fetch_at() {
  git init -q "$work/$1"
  git -C "$work/$1" fetch --depth=1 "https://github.com/Echo-As-Record/$1.git" "$2"
  git -C "$work/$1" checkout -q --detach FETCH_HEAD
  test "$(git -C "$work/$1" rev-parse HEAD)" = "$2"
}
fetch_at tenon-host 2a120cbbf22b080ad6cc1746eb320067976c1a5d
fetch_at Echo-As-Record 50c512331008dc32a4de8eb1884d4ed712d1e2b5
cargo build --release --locked --manifest-path "$work/tenon-host/Cargo.toml"
UV_PROJECT_ENVIRONMENT="$work/ear-env" uv sync --project "$work/Echo-As-Record" --locked --no-dev --python 3.14
docker pull postgres:17-alpine
"$work/ear-env/bin/python" -ISB tests/live.py \
  --ear "$work/Echo-As-Record" \
  --ear-python "$work/ear-env/bin/python" \
  --tenon "$work/tenon-host/target/release/tenon"
```

[联调驱动](../tests/live.py)只接收可信工具和代码路径，不接收现有实例地址、数据库、令牌或用户文件。它创建无网络 PostgreSQL 容器和私有套接字目录，调用 Core 的 CLI 进行初始化、暂存和登记，再由 Tenon 启动 Core 与处理器。测试客户端先核对回环实例身份，再注册合成账号、启用、上传和查询；没有把账号令牌交给模块。

预期看到：

```text
example.text_count.main → 字符数：6，同 ID 重传未产生第二条记录。
默认停用、不补扫、输入筛选、错误不发布、账号隔离和停用后历史回读通过。
```

## 3. CI 与排错

[GitHub Actions](../.github/workflows/check.yml)对 PR 和主分支、开发分支推送运行离线测试。模板原仓库在 `main` 上还运行真实联调。派生仓库默认不自动下载和运行整套平台，可在审核分支代码后用 **Actions → Package checks → Run workflow** 手动触发。修改业务后请同步替换真实联调的输入和断言。

| 症状 | 优先检查 |
|---|---|
| 直接启动脚本失败 | 它等的是宿主初始化帧和管理员暂存凭据，不是输入文本；先跑离线测试 |
| `inspect` 失败 | `command` 的相对路径、权限、清单语法及服务版本；检查的是成品目录而非整个仓库 |
| 模块处于 Waiting | Core 是否 Ready，是否授予双向许可，服务主版本与最低次版本是否相容 |
| 目录里找不到模块 | Tenon 的安装不会替代 Ear 登记；核对实例、安装身份与配置 |
| 无任务或一直排队 | 核对当前账号开关、首次上传、类型、`format=null`、媒体类型、补充依赖和实际绑定 |
| `input-too-large` / `invalid-input` | 文件是否超过 128 KiB，是否是 UTF-8。输入超限不能截断为成功 |
| `complete` 已返回但看不到结果 | 按原批次检查最终状态；候选收到不等于事务已经提交 |

不要在工单里粘贴真实原件、凭据或完整控制帧。报告问题时提供最小合成输入、版本号、阶段、预期与实际状态即可。
