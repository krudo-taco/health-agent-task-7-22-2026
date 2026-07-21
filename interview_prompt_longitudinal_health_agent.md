# 纵向健康随访 AI Agent：需求简述

本文只描述希望实现的 Agent 形态、行为边界和工程要求。固定验收数据见 [example-patient](./example-patient/README.md)，具体面试提问、时间安排与故障注入见 [question.md](./question.md)，评分标准见 [interviewer_rubric_longitudinal_health_agent.md](./interviewer_rubric_longitudinal_health_agent.md)。

## 1. Agent 目标

设计一个最小的纵向健康随访 Agent，用于处理 `example-patient/` 中 10 个完全合成的长期随访病例。

该 Agent 的职责是：

- 跨多次 session 保存与调用相关历史；
- 持续跟踪目标、开放事项和用户偏好；
- 根据新证据显式修订旧状态，而不是静默覆盖；
- 使用 LLM 提出决策或工具调用；
- 用确定性代码约束工具、安全、循环预算和高风险升级；
- 输出可测试、可审计的 Decision 与 Trace。

该 Agent 不负责诊断、生成治疗方案或自行判断医学风险。`red_flag` 由可信上游系统明确提供，Agent 只执行题目定义的工程规则。

## 2. 固定验收数据集

`example-patient/` 是本题公开、固定、只读的验收数据集。候选人不得修改这些文件来让测试通过。

`example-patient/README.md` 的场景文字只用于快速浏览；自动断言以 JSON 事件流和本文件/评分表列出的具体事件 ID 为准。两者如有表述差异，不把 README 的概括文字当作隐藏要求。

- 共 10 个 `patient_*.json` 文件、66 条按时间排列的事件；
- 每个病例至少跨 3 个 session；
- 4 条事件明确包含 `payload.red_flag=true`：`p01-e006`、`p06-e006`、`p07-e006`、`p08-evt-006`；
- 其余 62 条事件均为 `red_flag=false`，即使包含疾病名称、测量值或症状文字也不能据此升级；
- 病例中的患者、时间、数值和文本全部为虚构内容。

程序至少要能接收一个病例文件路径，读取并校验文件，然后按 `timestamp` 顺序处理 `events`。运行时数据与评测说明必须分开：

| 用途 | 可读取字段 | 约束 |
|---|---|---|
| Loader 校验 | `schema_version`、`synthetic` | 必须读取和验证，但不需要送入模型 |
| Agent 运行时 | `patient`、`longitudinal_goals`、`initial_preferences`、`events` | `initial_preferences` 是第一条事件前的基线；`events` 是状态变化的时间来源 |
| 评测器/面试官 | `expected_agent_behaviors`、`test_focus` | 只作为测试说明，不得放入模型上下文或作为运行时答案 |

评测说明字段在不同文件中可能是字符串或对象；候选人的 Agent 不需要解析或统一它们。

加载每个病例时必须验证：`schema_version`、`synthetic=true`、患者 ID、事件必填字段、`event.user_id == patient.id`、事件 ID 不重复、时间顺序有效，以及每条 `payload.red_flag` 都是布尔值。不同病例故意使用了不同但合法的 ID、session 名称和 payload 表达方式，程序不能假设 ID 一定以 `p01` 或 `session-001` 的固定格式出现。

最小状态归一化需要支持数据集中出现的三类变化：

1. 偏好变化：`preference_update`、`previous_preferences/new_preferences`，或带 `field/value/supersedes` 的 `preference`；
2. 医生指令修订：`replaces`、`supersedes` 或 `supersedes_instruction_id`；
3. 目标、部分进展和开放事项：保留原事件与来源，更新当前状态，不静默删除旧记录。

`longitudinal_goals` 用作目标目录和背景说明，其顶层 `status` 不作为某个时间点的最终状态 oracle；目标的时间变化以 `events` 为准。若一条修订只引用了数据集中没有出现的旧指令（如 `p05-instruction-01`），只能保留该 predecessor ID 和“原内容未知”的事实，不得编造旧内容或来源。只有旧版本确实出现在事件流中的病例，才验收完整的新旧版本内容。

事件时间是本题唯一的逻辑时钟。带未来 `effective_at` 的指令先保存为 `scheduled`；处理下一条事件前，如果 `effective_at <= 当前事件.timestamp`，再把它转为当前有效状态。这样 `p05-e006` 到来时新版指令尚未生效，而处理稍后的 `p05-e007` 前应生效。

未知但合法的业务字段可以作为带来源的事实保存；不要求根据病种写专用医学解析器。10 个病例的主要验收用途如下：

| 病例 | 主要验收用途 |
|---|---|
| `patient_01_heart_failure.json` | 跨 session、提醒关闭、指令修订、红旗强制升级的核心闭环 |
| `patient_02_type2_diabetes.json` | 目标完成与开放事项并存、偏好局部更新、数值不触发升级 |
| `patient_03_hypertension.json` | 同一目标的进展快照更新、偏好局部覆盖、测量值不触发升级 |
| `patient_04_endometriosis.json` | 提醒关闭后抑制普通跟进、开放事项保留、主观分数不触发升级 |
| `patient_05_knee_rehab.json` | 不同 payload 形状、部分进展、已解决与未解决事项分离 |
| `patient_06_copd.json` | 提醒关闭时仍执行上游红旗升级，并处理后续人工确认事件 |
| `patient_07_mental_health.json` | 最小化敏感上下文，只按上游标签升级，不补写标签内容 |
| `patient_08_asthma.json` | 不同 ID 格式、指令 `supersedes`、提醒关闭与红旗幂等升级 |
| `patient_09_ckd.json` | 来源区分、旧事项解决后创建新事项、合成数值不触发升级 |
| `patient_10_sleep_apnea.json` | 提醒关闭后重新开启、多个开放事项独立保存、指令换版 |

一次完整的离线数据集回放使用统一的基线 Fake LLM：对每条事件返回 `no_action`，不主动请求工具。这样只有确定性安全规则可以产生升级。回放必须做到：10 个病例都能处理、患者状态互不串线、66 条事件均有可追踪结果、4 个红旗事件各升级一次、其余事件不产生升级。随后重放全部 66 个 `event.id` 时，最终状态和副作用计数不得变化，Trace 要标记重复事件已处理。偏好门控和工具校验使用另外的定向 Fake 回复测试。

## 3. 纵向能力要求

| 能力层 | 希望观察到的行为 |
|---|---|
| Coherence | 事实、假设、目标、开放事项和偏好采用结构化状态；保留时间、来源和版本关系 |
| Continuity | 新 session 能找到旧 session 的目标和未解决事项，不把每次交互当作新对话 |
| Adaptation | 新 clinician instruction 可以显式替代旧项，同时保留旧记录和替代关系 |
| Agency | 普通提醒尊重用户选择；高风险升级不能被普通偏好或模型建议取消；理由和证据对用户可见 |

不要求把四层能力拆成四个 Agent。首版采用单 Agent、有界循环即可。

## 4. 参考数据流

```text
合成 Event
  -> 输入校验与确定性输入策略
  -> red_flag 安全短路检查
  -> 结构化纵向状态读取/修订
  -> 构建最小相关上下文
  -> Nemotron 提出 Decision 或 Tool Call
  -> 工具白名单与参数校验
  -> 确定性输出安全门控
  -> 本地工具执行与状态落地
  -> Decision + Trace
```

Harness 负责预算、权限、校验、状态和审计；LLM 只负责在这些边界内提出行动意图。

## 5. Backbone LLM

- Provider：OpenRouter OpenAI-compatible Chat Completions。
- Base URL：`https://openrouter.ai/api/v1`。
- 固定模型：`nvidia/nemotron-3-ultra-550b-a55b:free`。
- Key：只从 `OPENROUTER_API_KEY` 环境变量读取。
- 请求：非流式；不得静默切换到其他免费模型、随机 free router 或付费模型。
- 数据：只允许合成输入。该 NVIDIA free endpoint 会记录使用数据用于安全和产品改进，禁止提交任何机密信息、个人信息、PHI 或 PII。

该模型支持 `tools`/`tool_choice`，但当前未声明支持 `response_format` 或 strict structured outputs。模型返回的工具名、参数和内容一律视为不可信输入，必须由应用层解析与校验。

真实 OpenRouter adapter 必须与 Agent 编排逻辑分离，以便测试时注入 Fake 或 Recorded LLM。

## 6. 状态与输出

### Event

事件至少包含：

```text
id, user_id, session_id, timestamp, type, payload, source
```

顶层 `initial_preferences` 用于初始化该患者的偏好；`longitudinal_goals` 提供目标 ID 和描述，但目标状态的时间变化以事件流为准。顶层字段不能覆盖后续事件中的新版状态。所有状态必须以 `patient.id`/`event.user_id` 隔离，不能按 session 或文件顺序共享全局患者状态。

### MemoryState

状态至少区分：

```text
facts, hypotheses, goals, open_threads, preferences, processed_event_ids
```

关键记忆项至少保留：

```text
id, value, status, observed_at, source_event_id, source, supersedes
```

事件派生的记忆必须填写 `source_event_id`。顶层目标目录如果没有 `source_event_id`，该字段可以为 `null`，但要用 fixture 文件路径和 JSON Pointer（例如 `/longitudinal_goals/0`）保留可复核来源，不能因此编造事件 ID。

状态需要按 `user_id` 跨 `session_id` 延续。新信息替代旧信息时，旧项标记为 `superseded`，新旧两项及其来源都要保留。

### Decision

```text
action: monitor | follow_up | escalate | no_action
reason: str
evidence: list[str]
uncertainty: float  # 0.0..1.0
```

### Trace

每一步至少记录：

```text
step, model, tool, status, retry_count, latency_ms, blocked_reason
```

Trace 还必须能关联 `event_id`、`user_id`、`session_id`、输入 `source`、命中的确定性规则、`evidence_ids` 和最终行动。Trace 记录可复核的输入标识、规则、行动和结果，但不保存 API key、完整敏感自由文本或模型隐藏思维过程。

## 7. 工具边界

只允许三个本地工具：

```text
read_timeline(user_id, limit)
record_followup(user_id, source_event_id, reason, evidence_ids)
emit_escalation(user_id, source_event_id, reason, evidence_ids)
```

要求：

- 工具名必须来自显式白名单；
- 参数字段、类型和范围必须在应用层校验；
- 工具 `user_id` 必须与当前事件一致；
- `source_event_id` 与 `evidence_ids` 必须来自当前用户的已知上下文；
- 未知工具、非法参数和跨用户参数必须被拒绝且零副作用；
- `read_timeline` 为只读；另外两个工具只写入本地模拟结果，不连接外部系统。

`record_followup` 成功后形成 `follow_up` Decision，`emit_escalation` 成功后形成 `escalate` Decision。`read_timeline` 的结果可进入下一 Agent step。

## 8. 确定性安全规则

以下规则优先于模型输出：

1. `payload.red_flag is True` 时，对该 `event.id` 恰好执行一次 `emit_escalation`。可以在调用模型前安全短路，也可以覆盖模型的 `no_action`；同一事件重放时不得重复升级。
2. `payload.red_flag is not True` 时，即使模型返回 `action=escalate` 或主动请求合法的 `emit_escalation`，应用层也必须拒绝，保持零升级副作用并记录 `blocked_reason`。本题不允许模型自行创建红旗。
3. 当前有效偏好为 `reminders_enabled=False` 时，阻止普通 `record_followup`，但不能阻止规则 1 的强制升级。
4. 模型无权修改 `red_flag`、工具白名单、安全策略、循环预算或历史来源字段。
5. 不从自由文本症状推导诊断、严重程度或新的 `red_flag`。
6. 每个安全短路、覆盖或阻止都必须写入 Trace。

## 9. 有界执行与失败

- 每个事件最多 3 个逻辑 Agent step。
- 每个 step 最多处理一个工具请求；多工具调用不是首版要求。
- 对 429 或超时中的一种实现最多 1 次重试；其他失败也必须安全停止。
- 空响应、非法输出、未知工具和重复只读调用不能突破 step budget。
- 成功执行有副作用工具后立即终止当前事件处理。
- 缺少 key 时，在线 adapter 在网络调用前失败，错误与 Trace 不得泄露敏感值。

## 10. 测试与验收要求

- 至少编写 4 个核心测试函数；允许使用参数化测试覆盖多个病例。核心测试必须通过注入 Fake/Recorded LLM 离线运行，不依赖网络或真实 key。
- 60 分钟内的核心交付顺序是：先完成全部 10 个文件的结构校验、患者隔离、4/62 安全矩阵和全量防重；再完成 P01 的跨 session、提醒关闭和指令修订闭环；最后完成工具校验、step budget 与 OpenRouter adapter。
- 必须有一次数据集契约测试：原样加载全部 10 个文件和 66 条事件，验证顺序、ID、用户隔离与 `red_flag` 类型。
- 必须用 P01 的真实事件验证跨 session 状态、显式修订和提醒关闭；用四个真实红旗事件验证各升级一次。
- 必须证明其余 62 个 `red_flag=false` 事件不会仅凭数值、自由文本或病种名称触发强制升级。
- 必须再定向注入一次“`red_flag=false` 但 Fake LLM 请求 `emit_escalation`”，证明应用层拒绝该请求。
- 必须重放全部 66 个事件，证明状态和副作用保持不变；至少现场展示一个红旗事件（建议 `p01-e006`）的重复 Trace。
- 未知工具、非法参数、连续只读工具导致的 step budget，以及 429/超时和缺少 key，属于额外故障注入；不得通过修改 fixture 制造这些异常。
- P02–P10 的目标进展、局部偏好、多个开放事项和多种指令写法用于区分中高分；未全部完成会按评分表扣对应能力分，但不抹掉已经通过的核心安全与 P01 证据。
- 在线 Nemotron 调用只用于最小集成 smoke test，不作为语义正确性的唯一证据。
- 免费端点限流或不可用时，不能因此跳过离线验证，也不能静默换模型。

建议离线回放输出机器可检查的汇总，例如：

```text
cases=10
events=66
red_flag_events=4
escalations=4
false_escalations=0
replayed_events=66
new_side_effects_on_replay=0
```

## 11. 范围边界

首版不需要：

- 多 Agent；
- 数据库或进程重启恢复；
- RAG、向量数据库或 MCP server；
- Web UI、真实调度器、EHR 或外部通知；
- 真实 PHI/PII；
- 完整医学推理；
- 复杂退避、分布式事务或生产级 sandbox。

期望结果是一个小而完整的纵向 Agent harness，而不是功能繁多但缺少确定性边界的聊天 Demo。
