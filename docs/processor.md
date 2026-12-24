# Processor：一份原件，一次尝试

[返回首页](../README.md) · [参考实现](../main.py) · [黑盒协议测试](../tests/test_package.py)

## 先看业务

上传 `你好，Ear`（无换行）的 UTF-8 字节，`type=text_note`、`format=null`、`media_type=text/plain`。已启用时，Core 创建一条基础记录和一个处理任务。示例按 Unicode 码点计数，只产生一条候选，不把原文复制进结果：

```json
{
  "type": "character_count",
  "evidence": "computed",
  "started_at": "2026-12-20T12:00:00Z",
  "ended_at": null,
  "content": "字符数：6"
}
```

`started_at` 与 `ended_at` 取自这份原件。文本为空时计数是 0，仍输出一条记录；其他业务若没有命中，可成功提交 `records=[]`。非法 UTF-8 返回 `invalid-input`。算法算错不能用“已送达”解释为正确。

每次尝试只能处理这份原件。即使同一账号同时上传了第二份，也不能用同一 `handle` 读取它、替它写入记录或继承它的计算内容。跨来源汇总属于另行授权的 [App](roles.md)。

## 启动与调用方向

```text
Tenon → Module    tenon.initialize（身份、版本、实例、配置、依赖快照）
Module → Tenon    同 id 回复 {}；再发 tenon.ready，等宿主回复 {}
Core   → Module   经 tenon.invoke 调用 example.count.start({ticket})
Module → Core     经 tenon.call 调用 accept({ticket,proof})，携带 parent_id
Core   → Module   返回本次 handle 和有限元数据，不包含账号或路径
Module → Core     回复 start：{accepted:true}；父调用到此结束
Module → Core     next({handle,offset:0}) → 一次性字节窗口
Module            接收原件、计算摘要和结果
Module → Core     complete({handle,size,sha256,records}) 或 fail({handle,reason})
Core              复核资格和声明，在同一事务中发布记录和任务终态
```

- 每行一帧 UTF-8 JSON-RPC 2.0，末尾 LF，含换行最多 1 MiB。stdout 只写协议，写完刷新；不要把日志、凭据、原文或设备信息混进去。请求编号在两个方向独立递增，通知无应答。不能把请求编号当成任务或业务去重键。
- `tenon.invoke` 的 `caller` 由宿主填入。本例只接受 `ear.core.main` 发来的已声明服务、版本和 `start`，参数只含 `ticket`。只从最新完整快照选定目标模块及兼容主版本，不能选“第一个提供者”。绑定改变后不能把尝试改投另一实例。
- `accept` 的 `parent_id` 是此次 **invoke 的编号**，不是自己发出的请求编号。`proof` 来自管理员暂存时生成的私有交付文件。本例使用已合并版本支持的基础交付方式，不在源码中预置凭据。`ticket` 只成功兑换一次，后续请求只传当前 `handle` 和方法所需字段。
- `next` 返回 `{endpoint,key,size}`，不是文件路径。在 Linux 抽象 Unix 地址 `NUL + endpoint` 上发送从十六进制解码的 32 字节 `key`，读取指定长度并核对 EOF。每窗最多 1 MiB、有效 5 秒、一次只能持有一个窗口。短读、越界或失联不能当作有效输入。空原件不申请窗口。
- 示例把输入限制为 128 KiB，因此只需一个窗口。扩大输入时必须循环申请并按实际字节推进偏移、增量计算 SHA-256；只改上限是不够的。最终 `size` 和 `sha256` 描述原件，而非输出。

## 从示例扩展到自己的处理器

输入组之间是并集，同组条件必须同时成立。省略格式限制表示不限，`unformatted=true` 专指无格式，不能同时给 `formats`。输出按完整 `(type, format, evidence)` 组合匹配；不允许拆开交叉使用。纯文本返回 `content`；结构化记录声明不可变的格式、Schema 和模板，返回 `format` 与 `data`，由 Core 渲染正文。处理器不指定用户、原件、记录 ID、生产者、批次，也不能产生 `base` 或 `user_stated`。

短任务只示范协议 1.0 的 `complete`（单帧，最多 100 条）。长任务不能阻塞协议读取：在其他工作线程或进程计算，处理取消和 `tenon.shutdown`，按需 `check`，并在租约内 `heartbeat`。当前基线初始租期 60 秒，建议约 20 秒续租；续租不能突破 30 分钟总时限。标准输出写入、并发调度、背压及所有资源预算在生产中都应有界，本例只面向可信的单槽短任务。

需要大量输出时，同时升级 `task_protocol`、`ear.task_context` 的需求与选择逻辑到 1.1，并实现 `stage`：按整数序号从 0 连续提交非空块，重传只重交同一块，最后用原件摘要、块数、总记录数和末块回执封存，不再附带 `records`。候选在发布前不可读，中断后不自动续算。不要只改清单就宣称支持 1.1。

## 失败不是零条结果

参数或调用者不符时拒绝 `start`。已接手且输入非法时使用 `fail`，不要上传异常栈。服务许可丢失、调用超时或连接断开时，停止当前工作，不自动重放。`accepted` 和 `received` 均不等于成功落库；由用户侧通过原 `processing_id` 查询状态。模块不得索取用户令牌自行对账。

权威版本：[Tenon 通信协议](https://github.com/Echo-As-Record/tenon-host/blob/2a120cbbf22b080ad6cc1746eb320067976c1a5d/docs/protocol/README.md) · [单原件任务协议及分块限制](https://github.com/Echo-As-Record/Echo-As-Record/blob/50c512331008dc32a4de8eb1884d4ed712d1e2b5/docs/development/task-context.md)。
