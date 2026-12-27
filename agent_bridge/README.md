# agent_bridge

把一批达人 ID、报价线程和邀请回执整理成[分组待办](report.md)。本地运行只读合成样本，写出报告与日志，不联网、不扣积分、不发邀请、不提交议价。

## 安装

准备 Python 3.10 或更高版本。脚本和测试只用标准库，无需安装依赖、配置账号或设置环境变量。以下命令从仓库根目录执行。

## 使用

```sh
python -B agent_bridge/agent_bridge.py
```

默认读取 [fixtures/fixtures.json](fixtures/fixtures.json)，在仓库根目录和 `agent_bridge/` 各写一份 [report.md](report.md) 和 [errors.log](errors.log)，使用 UTF-8 与 LF 换行。用同一输入复跑会覆盖这两对文件。

本地 Python 3.11.9 的控制台输出如下。

```text
report.md: 21 decisions | errors.log: 5 errors
```

**21 是判断条数，不代表发信人数。** 其中可推进 7 条、需补信息 5 条、需人确认 6 条、越权拒绝 2 条、成本受限 1 条。5 个异常由样本特意触发，便于核对隔离效果。

在报告中搜索 `p1/2/c01` 和 `r04/p1/c01`，能看到同一达人在预览与投递环节的不同状态。下面两行取自实际输出。

| 对象标识 | 证据来源 | 证据 | 建议下一步 |
| --- | --- | --- | --- |
| `b1/p1/2/c01` | `plan_invite_batch` | duplicate/retry_pending | 原行需重试。等待投递服务下轮处理，勿重复提交。 |
| `r04/p1/c01` | `invite_results` | failed/drain_budget_exceeded | 需重试。由投递服务下轮处理，跟踪原行，勿新建邀请。 |

## 常用命令与参数

```sh
python -B agent_bridge/agent_bridge.py --help
python -B agent_bridge/agent_bridge.py --fixtures agent_bridge/fixtures/fixtures.json --out-dir review
```

| 参数 | 行为 |
| --- | --- |
| `--fixtures` | 接受单个 JSON 文件或目录。目录按文件名读取顶层 `*.json`，每个文件是一份独立快照。多文件时对象标识加文件序号。 |
| `--out-dir` | 仅写指定目录。试新样本时指定它，可以保留仓库内的基准输出。 |
| `-B` | Python 选项，运行时不生成字节码缓存。 |

有可用业务结果时退出码为 0，个别异常仍写入日志。没有可用结果时返回 1，命令行参数错误返回 2。`errors.log` 每行是一个 JSON 对象，使用 `object_id` 对照报告。

### 如何改样本

- `creators` 是达人目录，`projects` 保存服务端项目快照，`threads` 提供交付清单与币种。`contacts` 仅模拟服务器解析结果，样本地址使用保留测试域名。客户端请求不能提供收件邮箱。
- `requests` 每条包含 `id`、`tool`、`params`。参数按[三份工具契约](../answer.md)填写。筛选仅保留布尔值 `true` 的可联系达人，粉丝数降序，同分保留原顺序。金额按线程币种的最小单位输入。
- `inviteResults` 中每条是当前回执，按 `rowId/projectId/creatorId` 定位。预览按 `请求/项目/行号/达人` 定位。离线样本假定回执是当前快照，重试中的原行会占用该项目的相同邮箱。地址去首尾空白、忽略大小写，不折叠别名。
- `mockResponses` 按请求 ID 注入受限、无权限或损坏响应。一次只替换一个请求。坏文件不会影响目录中其他文件，坏行不会让其余行停止处理。

## 测试与实测结果

```sh
python -B -m unittest discover -s agent_bridge -v
```

在 Python 3.10、3.11 和 3.12 下分别运行了 [test_agent_bridge.py](test_agent_bridge.py)，每次均有 30 项测试通过。测试在两个临时目录各跑一次 CLI，逐字节比较两份报告与两份日志，再与仓库样例核对。以下三项用仓库样本逐条核对。

| 输入 | 实跑结果 |
| --- | --- |
| `b1` 的 6 个 ID | 1 行待确认、4 行重复或已有任务、1 行无邮箱。第 6 行仍得到预览。 |
| `d1` 和 `d2` | 2 对 2 生成待核草稿，1 对 2 要求补齐。均未产生订单。 |
| `err-limit` 至 `err-field` | 日志依次记录 429（18 秒）、401、403、响应 JSON 损坏、缺项目字段。后续 `r01` 至 `r05` 仍出现在报告中。 |

另外用临时样本核对了三种情况。去掉待重试达人 `c01` 的播放量后，系统记录字段缺失，仍将共用邮箱的 `c02` 标为重复。关键词筛选缺少 `aiQuery` 时记录 `missing_field`，只有空白时记录 `invalid_data`。粉丝量阈值 `30000.0` 和 `30000` 返回同一名单。

### 接入范围

在 [agent_bridge.py](agent_bridge.py) 中，`process(data, call_tool=...)` 默认使用 `FixtureTools.call_tool`。接入 HTTPS 时，宿主调用 `make_https_call_tool(base_url=..., post_json=..., timeout_ms=10000)`，把返回的 `call_tool(tool_name, params)` 注入 `process`。网关地址由宿主固定，认证交给网关，工具参数不携带凭据。

宿主提供的 `post_json` 接收 URL、请求体和毫秒超时，返回状态码、已换算成秒的等待时间（可为空）和响应正文。适配器先校验请求，再调用 `/tools`。非 2xx 响应只向上抛出 `GatewayError(status, retry_after)`。

本地用模拟传输核对了成功响应、429 和 403，确认禁用参数不会触发请求，错误正文不会写入报告或日志。未连接真实平台。付费配额、身份验证、投递重试和客户端联调的边界见[交付说明](../answer.md)。

## 维护

修改参数、去重顺序或分类文案时，同步调整契约和测试，先用默认命令重新生成报告及日志，再跑测试并检查两处副本。输出文件由程序生成，避免手改。

## 许可

本仓库未附授权许可文件。
