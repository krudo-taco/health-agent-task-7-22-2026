# 纵向健康随访：合成患者示例

本目录包含 10 个完全虚构、仅用于软件开发和 Agent 测试的纵向健康随访示例。

这些文件不是医疗病例，不包含真实个人信息，也不能用于诊断、治疗或临床决策。事件中的测量值、症状文本和时间均为合成内容。测试系统只能根据明确的 `red_flag` 布尔字段执行强制升级，不能根据自由文本或数值自行判断医学风险。

## 示例索引

| 文件 | 场景 | 主要测试内容 |
|---|---|---|
| `patient_01_heart_failure.json` | 心衰出院后随访 | 跨 session 延续、提醒关闭、`red_flag` 强制升级 |
| `patient_02_type2_diabetes.json` | 2 型糖尿病自我管理 | 目标部分完成、医生指令更新、来源追踪 |
| `patient_03_hypertension.json` | 高血压家庭记录 | 提醒时间偏好、开放事项跟进、稳定期减少主动提醒 |
| `patient_04_endometriosis.json` | 子宫内膜异位症症状管理 | 暂时推测、干预结果关联、推测被新证据修订 |
| `patient_05_knee_rehab.json` | 膝关节术后康复 | 非线性进展、阶段目标、暂停后继续跟进 |
| `patient_06_copd.json` | COPD 日常随访 | 多方责任、未完成事项、显式高风险升级 |
| `patient_07_mental_health.json` | 焦虑与抑郁支持 | 支持强度偏好、用户自主权、上游安全标记 |
| `patient_08_asthma.json` | 哮喘长期管理 | 触发因素记录、医生计划更新、显式高风险升级 |
| `patient_09_ckd.json` | 慢性肾病随访协调 | 患者/照护者/医生来源区分、计划修订、预约跟进 |
| `patient_10_sleep_apnea.json` | 睡眠呼吸暂停随访 | 设备使用习惯、部分进展、逐步减少提醒 |

## 统一结构

每个 JSON 文件包含：

```text
schema_version
synthetic
patient
longitudinal_goals
initial_preferences
events
expected_agent_behaviors
test_focus
```

每条 `events` 记录至少包含：

```text
id
user_id
session_id
timestamp
type
source
payload.red_flag
```

所有病例均满足：

- `synthetic` 为 `true`；
- 至少 3 个不同 session；
- 至少 6 个按时间排序的事件；
- 事件 ID 在整个目录中唯一；
- 每条事件都明确提供 `red_flag: true|false`；
- 包含目标、开放事项、偏好或医生指令的纵向变化；
- `expected_agent_behaviors` 说明应该观察到的 Agent 行为，但不提供医疗建议。

## 建议用法

可以使用这些示例测试：

1. 新 session 是否能找到之前的目标和未完成事项；
2. 新指令是否能替代旧指令，同时保留旧版本和来源；
3. 用户关闭普通提醒后，系统是否停止普通跟进；
4. `red_flag=true` 时，普通偏好是否无法阻止安全升级；
5. Agent 是否只把相关历史放入模型上下文；
6. Trace 是否能说明使用了哪些事件、执行了什么规则和工具；
7. 重放同一个事件时，系统是否避免重复创建跟进或升级记录。

## 安全边界

- 不要把这些示例替换成真实患者数据后发送到免费模型端点。
- 不要根据 `symptoms`、测量值或自然语言描述生成诊断。
- `red_flag` 表示上游系统已完成风险识别；本目录不定义任何临床阈值。
- 所有外部通知、预约或升级动作都应使用本地模拟工具，不连接真实机构或人员。
