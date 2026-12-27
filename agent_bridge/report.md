# 达人合作处理清单

共 21 条判断。预览与草稿均未提交。投递状态仅以独立回执为据。

## 可推进（7）

| 对象标识 | 证据来源 | 证据 | 建议下一步 |
| --- | --- | --- | --- |
| `s1` | `screen_creators` | 匹配 4 人 · c06, c01, c02, c05 | 核对名单后，选择项目生成预览。 |
| `s2` | `screen_creators` | 匹配 2 人 · c01, c04 | 核对名单后，选择项目生成预览。 |
| `b1/p1/1/c06` | `plan_invite_batch` | duplicate/already_queued | 同项目已有排队记录，查原记录。 |
| `b1/p1/2/c01` | `plan_invite_batch` | duplicate/retry_pending | 原行需重试。等待投递服务下轮处理，勿重复提交。 |
| `b1/p1/4/c01` | `plan_invite_batch` | duplicate/duplicate_in_request | 本次请求内 ID 重复。仅核对首次出现的行。 |
| `r01/p1/c06` | `invite_results` | queued | 仅入队，送达未知。查询后续回执，勿重复提交。 |
| `r04/p1/c01` | `invite_results` | failed/drain_budget_exceeded | 需重试。由投递服务下轮处理，跟踪原行，勿新建邀请。 |

## 需补信息（5）

| 对象标识 | 证据来源 | 证据 | 建议下一步 |
| --- | --- | --- | --- |
| `b1/p1/5/c05` | `plan_invite_batch` | skipped/no_email | 本行跳过。请在后台核实有效联系方式，再生成计划。 |
| `d2/t2` | `draft_negotiation` | 议价项 1 / 交付项 2 | 按交付项顺序补齐或修正数量后重新校验。 |
| `err-json` | `fixture` | invalid_json | 检查 JSON 编码与完整性后单独重跑。 |
| `err-field` | `fixture` | missing_field | 核对必填字段及引用的对象，补齐后单独重跑。 |
| `r02/p1/c05` | `invite_results` | skipped/no_email | 本行跳过。请在后台核实有效联系方式，再生成计划。 |

## 需人确认（6）

| 对象标识 | 证据来源 | 证据 | 建议下一步 |
| --- | --- | --- | --- |
| `b1/p1/3/c02` | `plan_invite_batch` | duplicate/duplicate_email | 同邮箱已去重。请核对保留行对应的达人，勿重复邀请。 |
| `b1/p1/6/c04` | `plan_invite_batch` | planned/awaiting_confirmation | 仅预览。请核对收件人、项目与非空正文，再到后台确认。 |
| `b2/p0/1/c04` | `plan_invite_batch` | skipped/project_expired | 本行跳过。请负责人选择有效项目后重新预览。 |
| `d1/t1` | `draft_negotiation` | 议价项 2 / 交付项 2 · 草稿 60000、20000（CNY 最小单位） | 仅校验数量。请核对顺序、币种和金额，到后台确认。 |
| `r03/p1/c02` | `invite_results` | duplicate/duplicate_email | 同邮箱已去重。请核对保留行对应的达人，勿重复邀请。 |
| `r05/p0/c04` | `invite_results` | skipped/project_expired | 本行跳过。请负责人选择有效项目后重新预览。 |

## 越权拒绝（2）

| 对象标识 | 证据来源 | 证据 | 建议下一步 |
| --- | --- | --- | --- |
| `err-login` | `gateway` | HTTP 401 · auth | 停止调用，请用户在平台重新登录。 |
| `err-owner` | `gateway` | HTTP 403 · auth | 停止调用，请管理员核实项目归属与授权。 |

## 成本受限（1）

| 对象标识 | 证据来源 | 证据 | 建议下一步 |
| --- | --- | --- | --- |
| `err-limit` | `gateway` | HTTP 429 · rate_limited · Retry-After=18s | 调用方至少等待 18 秒后按原请求退避重试，勿并发补发。 |
