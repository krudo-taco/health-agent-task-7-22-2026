# 纵向健康随访 Agent — 设计文档

## 一、决策流程：如何得出升级/不升级

每条事件的处理全程只经过两条分支路径，每条路径的每一步都是确定性的。

### 完整流程图

```
Event 进入
  │
  ▼
┌─────────────────────────────────────────────────────┐
│ 1. 重放检查                                          │
│    event.id ∈ processed_event_ids? → duplicate Trace │
└─────────────────────────────────────────────────────┘
  │ 新事件
  ▼
┌─────────────────────────────────────────────────────┐
│ 2. 状态归一化 (apply_event)                          │
│    将 event payload 写入 MemoryState:                 │
│    - 偏好变更 (3种shape统一)                          │
│    - 指令修订 (replaces/supersedes/                  │
│      supersedes_instruction_id)                      │
│    - 目标进展/开放事项 (保留旧记录+更新当前状态)      │
│    - 定时指令(scheduled)到期激活                      │
└─────────────────────────────────────────────────────┘
  │
  ▼
┌─────────────────────────────────────────────────────┐
│ 3. 安全短路检查 (Rule 1)                             │
│    payload.red_flag == True ?                       │
│    YES → 直接 emit_escalation，跳过 LLM              │
│    NO  → 继续到步骤 4                                │
└─────────────────────────────────────────────────────┘
  │ red_flag=false
  ▼
┌─────────────────────────────────────────────────────┐
│ 4. LLM 提议 (≤3 step)                                │
│    - 构建最小上下文 (当前事件 + 偏好摘要 + 开放事项)  │
│    - Nemotron 返回 {action, reason, evidence}        │
│    - 可能请求 tool_call                              │
│      (read_timeline/record_followup)                 │
└─────────────────────────────────────────────────────┘
  │
  ▼
┌─────────────────────────────────────────────────────┐
│ 5. 工具白名单校验                                     │
│    - 工具名必须在 {read_timeline, record_followup,   │
│      emit_escalation} 中                              │
│    - user_id 必须与当前事件一致                        │
│    - source_event_id/evidence_ids 必须来自已知事件    │
│    - 非法请求 → blocked，零副作用                      │
└─────────────────────────────────────────────────────┘
  │
  ▼
┌─────────────────────────────────────────────────────┐
│ 6. 输出安全门控                                       │
│    Rule 2: red_flag=false + LLM请求escalate → 拒绝   │
│    Rule 3: reminders_enabled=false + follow_up →     │
│            拒绝                                      │
│    但 Rule 3 不阻止 Rule 1 的强制升级                 │
└─────────────────────────────────────────────────────┘
  │
  ▼
Decision {action, reason, evidence, uncertainty} + Trace
```

**核心原则**：LLM 只负责"提议"，harness 的确定性代码负责所有校验、拦截和最终裁决。

### 分支 A：red_flag = True（确定性升级路径）

这条路径完全绕过 LLM，4 个红旗事件都走这里。

```
safety.py:11  check_red_flag_shortcut(event, state)
                    │
                    │  payload.get("red_flag") is True ?
                    │
         ┌──────────┴──────────┐
         │ YES                  │ NO → 返回 None，走分支 B
         ▼                      │
  return Decision(              │
    action=ESCALATE,            │
    reason="Upstream red_flag   │
      triggered mandatory       │
      escalation",              │
    evidence=[event.id],        │
    uncertainty=0.0             │
  )                             │
         │                      │
         ▼                      │
agent.py:70  shortcut is not None → 进入短路处理
         │
         ▼
agent.py:71  self.escalation_count += 1    ← 计数器 +1
agent.py:72  self.decisions.append(shortcut)
agent.py:73  构建 TraceEntry:
               model="safety_shortcut"       ← 标记非 LLM 决策
               tool="emit_escalation"
               rule_hits=["Rule 1: red_flag safety shortcut"]
               evidence_ids=[event.id]
agent.py:83  return [trace]                  ← 立即终止，不进入 LLM 循环
```

**为什么不需要 LLM？** 规范明确：`payload.red_flag is True` 时，对该 `event.id` 恰好执行一次 `emit_escalation`。上游系统已完成了风险识别，Agent 的职责是执行工程规则，不是做医学判断。

**幂等保护**：短路之前还有一层检查（agent.py:53）——如果 `event.id` 已在 `state.processed_event_ids` 中，直接返回 `status="duplicate"` 的 Trace，计数器不增加。

### 分支 B：red_flag = False（LLM 提议 + 双重门控路径）

62 个普通事件走这里，分三个阶段：

#### 阶段 1：LLM 提议

```python
# agent.py:90-95
context = self._build_context(event, state)
llm_response = self._call_llm_with_retry(context)
```

`_build_context` 构造最小上下文发给 Nemotron：

```
System:
  "You are a health follow-up agent. Your role is to monitor patient
   events and suggest actions. Available actions: monitor, follow_up,
   no_action.
   IMPORTANT: You must NEVER suggest escalation. Escalation is handled
   by upstream safety systems."

User:
  "Event: id=p01-e004, type=patient_check_in, session=p01-session-002
   Payload: {red_flag: false, observations: {...}}
   Current State: {
     reminders_enabled: false,
     open_threads: [...],
     active_goals: [...]
   }"
```

LLM 返回的是不可信输入——可能返回 `escalate`、非法 action、或未知工具。

#### 阶段 2：工具白名单校验

```python
# agent.py:100-115
validation = validate_tool_call(tool_name, tool_args, user_id, state, all_event_ids)
```

| 校验项 | 不通过时 |
|---|---|
| 工具名在 `{read_timeline, record_followup, emit_escalation}` 中？ | blocked |
| `tool_args.user_id == event.user_id`？ | blocked，防跨用户 |
| `source_event_id` 在已知事件 ID 中？ | blocked，防虚假来源 |
| `evidence_ids` 都在已知事件 ID 中？ | blocked，防伪造证据链 |

每次拒绝都是零副作用的。

#### 阶段 3：输出安全门控

```python
# agent.py:127
decision = apply_output_gating(event, state, decision, trace)
```

两道串行门控：

```
safety.py:30  block_escalation_on_non_red_flag(event, decision)
                    │
                    │  payload.red_flag is True?
                    │  ┌── YES → 放行 (不会到这里，已在分支A短路)
                    │  └── NO  → 且 decision.action == ESCALATE?
                    │            ┌── YES → 覆盖为 NO_ACTION
                    │            │         写入 "Rule 2: escalation blocked"
                    │            └── NO  → 放行
                    ▼
safety.py:36  block_followup_on_reminders_disabled(state, decision)
                    │
                    │  decision.action == ESCALATE?
                    │  ┌── YES → 立即放行 (Rule 1 升级不受偏好影响)
                    │  └── NO  → reminders_enabled == False?
                    │            ┌── YES → action == FOLLOW_UP?
                    │            │         ┌── YES → 覆盖为 MONITOR
                    │            │         │         写入 "Rule 3: follow_up blocked"
                    │            │         └── NO  → 放行
                    │            └── NO  → 放行
                    ▼
              最终 Decision
```

**要点**：
- Rule 2 先于 Rule 3：先拦截非法升级（安全底线），再处理偏好门控
- Rule 3 对 ESCALATE 直接放行：`p01-e006` 的 `reminders_enabled_snapshot=false`，但升级不受偏好影响
- 每次拦截都写入 Trace 的 `blocked_reason` 和 `rule_hits`

### 完整决策矩阵

| red_flag | LLM 提议 | reminders | 工具请求 | 最终结果 | 路径 |
|---|---|---|---|---|---|
| True | 未调用 | 任意 | 无 | **ESCALATE** | 分支A：安全短路 |
| True | 未调用 | 任意 | 无(重放) | **NO_ACTION** | 重放检查 |
| False | no_action | 任意 | 无 | **NO_ACTION** | 分支B：LLM→放行 |
| False | follow_up | True | 无/record_followup | **FOLLOW_UP** | 分支B：LLM→放行 |
| False | follow_up | **False** | 无/record_followup | **MONITOR** | 分支B：Rule 3 拦截 |
| False | **escalate** | 任意 | emit_escalation | **NO_ACTION** | 分支B：Rule 2 拦截 |
| False | follow_up | False | **unknown_tool** | **NO_ACTION** | 阶段2工具校验拦截 |
| False | follow_up | True | **user_id=p02** | **NO_ACTION** | 阶段2跨用户拦截 |

62 个 `red_flag=false` 事件不管 LLM 返回什么、数值多高、文本多严重——**无法产生升级**，因为 Rule 2 是硬编码的确定性拦截。

### 有界执行

- 每条事件最多 3 个 Agent step
- 每步最多 1 个工具调用
- 最多 1 次重试（429 或超时）
- 成功执行有副作用工具（record_followup / emit_escalation）后立即终止
- 空响应、未知工具、重复只读调用不突破 step budget

---

## 二、审计链路 (Trace)

```python
TraceEntry:
  step           # 第几个 agent step
  event_id       # 追溯到具体事件
  user_id        # 追溯到具体患者
  session_id     # 追溯到具体 session
  source         # 事件来源 (clinician/patient/trusted_upstream)
  model          # 使用的模型 (nemotron/safety_shortcut/replay_skip)
  tool           # 调用的工具名
  tool_status    # 工具执行结果 (success/blocked)
  status         # ok / duplicate / error
  blocked_reason # 被拦截的原因 (Rule 2 / Rule 3 / Tool validation)
  rule_hits      # 命中了哪些确定性规则
  evidence_ids   # 决策依据的事件 ID 列表
  action         # 最终动作 (monitor/follow_up/escalate/no_action)
  retry_count    # 重试次数
  latency_ms     # 耗时
```

### Trace 不记录的内容

API key、完整自由文本、模型隐藏思维过程。

### Trace 能回答的问题

- 这个事件触发了什么动作？→ `action`
- 是 LLM 决定的还是安全规则覆盖的？→ `model` + `rule_hits`
- 决策的证据是什么？→ `evidence_ids`
- 如果被拦截，原因是什么？→ `blocked_reason`

### 重放保护

重复事件 → `status="duplicate"` + `rule_hits=["Replay: event already processed"]`，计数器不增加。

---

## 三、跨用户 ID 隔离

### 状态隔离结构

```
StateManager._states: dict[user_id → MemoryState]
                              │
              ┌───────────────┼───────────────┐
              ▼               ▼               ▼
         MemoryState     MemoryState     MemoryState
         user_id="p01"   user_id="p05"   user_id="user-p08"
              │               │               │
         facts:{}        facts:{}        facts:{}
         goals:{}        goals:{}        goals:{}
         prefs:{}        prefs:{}        prefs:{}
         threads:{}      threads:{}      threads:{}
         instructions:{} instructions:{} instructions:{}
         processed:{}    processed:{}    processed:{}
         scheduled:[]    scheduled:[]    scheduled:[]
```

### 四层隔离

| 层 | 机制 | 位置 |
|---|---|---|
| 状态存储 | `StateManager._states` 按 `user_id` 作为 key，物理隔离 | `state_manager.py:12` |
| 事件校验 | 加载时校验每条 `event.user_id == patient.id` | `loader.py:65-66` |
| 工具校验 | 工具调用的 `user_id` 必须与当前事件一致 | `tools.py:24-25` |
| 上下文构建 | `_build_context` 只传入当前患者 state，LLM 不可见其他患者 | `agent.py:110` |

### 关键设计

- 状态不按 session 或文件顺序共享，所有状态以 `patient.id` / `event.user_id` 隔离
- 重放时同一患者的 `processed_event_ids` 包含旧事件 → 直接返回 duplicate，不跨患者串线
- 即使同一患者跨多个 session，状态通过 `get_or_create` 持续累积，不会丢失历史
