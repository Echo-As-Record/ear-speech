# 判断业务角色

[返回首页](../README.md) · [清单与身份](package.md)

角色由模块在 Ear 业务流程中的职责决定，不由所用语言、算法或服务数量决定。下面用同一个场景说明分工。

| 想实现的功能 | 角色 | 数据边界 |
|---|---|---|
| 从一个来源采集一份文本，保留采集时间并上传 | Collector | 负责产生原始数据，不冒充 Core 写记录 |
| 给这份文本计算字符数 | Processor | 只拿本次尝试对应的一份输入，输出零到多条候选 |
| 查看一周内多份文本的统计，允许用户筛选 | App | 通过获准的服务读取多条记录，业务状态由应用自己维护 |

## Collector：先厘清收件边界

本模板的验证基线**没有通用 Collector 软件包登记和执行流程**。不要只把清单中的 `role` 改成 `collector`，不要给本机模块嵌入个人 Bearer 或数据库密码。已有客户端的 HTTP 上传与模块的业务角色是不同问题。

设计采集器时先说明：原始数据如何划分、来源身份与采集设备如何区别、事件时间如何取得、重复上传如何保持同一身份、失败是否会丢失未确认的数据。服务端首次收件生成基础记录，重传不是重复创建记录的理由。客户端契约见 [Ear HTTP 规范](https://github.com/Echo-As-Record/Echo-As-Record/blob/50c512331008dc32a4de8eb1884d4ed712d1e2b5/API-Standard.md)。

## Processor：使用本仓库的可运行入口

对应 [处理器指南](processor.md)。模块随包声明输入和输出，由 Core 主动分配任务，不扫库、不轮询。一个任务内部可以切片、分窗，不能用另一份原件补充上下文。输入授权、调用外部模型的授权和外发许可互不替代。

## App：从页面和用户意图出发

App 需要自己的业务服务、页面和权限声明；它不是一个把 `start` 换成 `get` 的 Processor。开发时应替换示例入口、清单、打包白名单和测试。

1. 在 `modules.extensions.ear` 声明 `role = "app"`、请求的能力和 `app` 扩展；声明必要依赖 `ear.context` 1.0，提供自己的业务服务。`app.ui` 指出页面，`app.exports` 指出服务、方法、槽位及单项方法的 `needs`。当前 UI 仅实现受限子集。
2. 客户端请求 Core 的 `/app-calls`。Core 核对身份、账号授权和实际绑定，只传短期 `user_context`。应用在本次调用中用交付证明反向调用 `resolve`，按返回的 `subject` 隔离私有状态，不依赖用户名或猜测账号 ID。
3. 确实需要时才申请 `records.read`。当前语义是该账号全部记录而不是某一类，不包含原件、写入、外发或长期后台执行。按服务契约分页读取，撤权后停止。应用写入由应用负责幂等、修订检查和未知结果对账。
4. App 走 `stage` 和 `publish`，不要使用处理器专属登记命令。重点测试跨账号、过期句柄、错误安装或版本、拒绝授权、写入冲突和停用恢复。

详见 [应用网关](https://github.com/Echo-As-Record/Echo-As-Record/blob/50c512331008dc32a4de8eb1884d4ed712d1e2b5/docs/development/apps.md) 与 [页面和调用 Schema](https://github.com/Echo-As-Record/Echo-As-Record/tree/50c512331008dc32a4de8eb1884d4ed712d1e2b5/contracts/ui)。这里没有附带虚假的 Collector 或 App 可运行实现。
