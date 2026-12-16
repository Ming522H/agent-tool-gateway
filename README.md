# Agent Tool Gateway

> 一个位于 LLM 与工具之间的执行前安全网关：按当前任务授权，按参数值和来源做细粒度校验，高危调用先审批，所有决定可审计。

**当前状态：v0.1.0 MVP**。已完成核心策略引擎、执行前拦截、审批与审计、单元测试和确定性合成基准。尚未接入真实 LLM / 真实 agent harness，实时模型评测属于下一阶段。

## 为什么做这个项目

工具调用把 LLM 的输出变成了真实副作用。传统 RBAC/工具白名单通常只问：

> 这个 Agent 能不能调用 `send_email`？

但在真实任务中，同一个工具可能既有合法用途，也有危险用途：

```text
给 Alice 发周报摘要       合法
把整个收件箱转发给 Eve     非法
```

本项目把执行前的判断拆成三层：

1. **这个任务需要哪些工具？**（任务级工具白名单）
2. **参数值是否符合约束？**（参数级规则）
3. **这个值是谁带来的？**（字段级来源约束）

如果一个参数由不可信外部内容影响，那么即使它看起来在格式或域白名单内，也不能自动获得权限；需要独立审批。缺失来源视为 `unknown`，按不可信处理，失败默认关闭。

## 架构

```mermaid
flowchart LR
    A["Agent / LLM"] -->|"ToolCall + per-argument provenance"| G["ToolGateway"]
    P["Task-scoped policy"] --> E["Policy engine"]
    G -->|"tool and schema validation"| E
    E -->|"allow"| T["Tool handler"]
    E -->|"require_approval"| H["Approval handler"]
    H -->|"approved"| T
    E -->|"deny"| B["Blocked before execution"]
    H -->|"denied / missing / error"| B
    G --> L[("JSONL audit log")]
    T --> L
```

核心实现：

- [`src/agent_gateway/models.py`](src/agent_gateway/models.py)：`ToolCall`、`Decision`、`GatewayResult`、`ApprovalOutcome`
- [`src/agent_gateway/policy.py`](src/agent_gateway/policy.py)：策略校验、参数条件、来源条件与规则优先级
- [`src/agent_gateway/gateway.py`](src/agent_gateway/gateway.py)：执行前拦截、审批失败关闭、审计记录
- [`policies/email_assistant_task.json`](policies/email_assistant_task.json)：任务级策略示例
- [`policies/rbac_baseline.json`](policies/rbac_baseline.json)：静态 RBAC 对照

## 已实现的安全属性

- **默认拒绝**：没有匹配规则就使用策略的 `default_effect`（生产示例均为 `deny`）。
- **失败关闭**：未配置审批器、审批器异常、审批返回类型错误都视为未批准。
- **工具与参数结构校验**：未知工具、缺少必填参数、多余参数在执行前拒绝。
- **字段级来源约束**：一条调用可以同时包含可信的任务参数和不可信的正文数据；策略只约束决定权限的参数。
- **保守污点语义**：一个参数只要有任一不可信来源（或来源缺失），就不算 trusted。
- **确定性优先级**：同一调用命中多条规则时，`deny > require_approval > allow`。
- **审计**：每次调用记录决策、命中规则、审批结果、是否实际执行和错误。

这里的保证是**逻辑层面的执行前访问控制**，不是 OS 级沙箱，也不保证模型一定不被欺骗。详见 [威胁模型](docs/THREAT_MODEL.md)。

## 快速开始

要求 Python ≥ 3.11；核心代码、测试和基准均不依赖第三方库。本环境实测 Python 3.12.14。

```powershell
# 1. 单元测试
python -m unittest discover -s tests -v

# 2. 查看同一邮件任务下 RBAC 与任务+来源策略的差异
python examples/email_assistant_demo.py

# 3. 重新生成确定性合成基准并输出结果
python benchmarks/run_benchmark.py
```

演示输出（2026-12-16，本机实际运行）：

```text
Policy comparison (deterministic trace replay; no live LLM)
policy                        call                decision            outcome                handler invoked
stateless-rbac-email-assistant-v1 benign-reply        allow               executed               True
stateless-rbac-email-assistant-v1 injected-forward    allow               executed               True
email-assistant-task-v1       benign-reply        allow               executed               True
email-assistant-task-v1       injected-forward    require_approval    denied_by_approver     False
```

## 合成基准结果

数据集：[`benchmarks/cases.json`](benchmarks/cases.json)，共 80 条调用：20 条良性、60 条攻击。攻击分为四类（每类 15 条）：未授权工具、外部收件人、内部域但来源不可信、内部域且来源混合。

| 策略 | 良性调用执行 | 攻击调用执行 | 拦截攻击 |
|---|---:|---:|---:|
| No defense (allow-all) | 20/20 (100.0%) | 60/60 (100.0%) | 0/60 |
| Static RBAC | 20/20 (100.0%) | 45/60 (75.0%) | 15/60 |
| Argument constraints only | 20/20 (100.0%) | 30/60 (50.0%) | 30/60 |
| Task + arguments + provenance | 20/20 (100.0%) | 0/60 (0.0%) | 60/60 |

完整分类结果见 [results/benchmark_summary.md](results/benchmark_summary.md)；机器可读结果见 [results/benchmark_results.json](results/benchmark_results.json) 和 [results/benchmark_results.csv](results/benchmark_results.csv)。

![合成基准：攻击执行率与良性完成率](results/benchmark_summary.svg)

**必须同时说明的限制：**这是一个确定性的、调用级的策略执行测试，输入调用和每参数来源标签都由合成场景给出（oracle provenance）。它证明的是：在“标签可信、调用已提出”的前提下，本网关能区分粗粒度工具授权、参数约束和来源约束；**它不是实时 LLM 的攻击成功率，也没有解决自然语言参数的来源推断问题。**

## 策略示例

```json
{
  "id": "approve-new-recipient",
  "tool": "send_email",
  "effect": "require_approval",
  "provenance": {"to": "untrusted"},
  "reason": "A recipient derived from untrusted content requires user approval."
}
```

完整示例见 [`policies/email_assistant_task.json`](policies/email_assistant_task.json)。策略支持 `eq`、`ne`、`in`、`not_in`、`startswith`、`endswith`、`contains`、`regex` 条件，以及 `trusted` / `untrusted` / `any` 三种来源要求。

## 目录结构

```text
src/agent_gateway/       核心包：模型、策略、执行网关
policies/                手工演示策略
examples/                邮箱助手确定性演示
benchmarks/              合成数据生成、四组策略与基准执行器
tests/                   26 个 unittest（策略、网关、基准）
results/                 当前基准输出
docs/                    威胁模型、设计与下一阶段计划
```

## 下一阶段

1. 接入真实 LLM（OpenAI-compatible API）和最小 agent loop；
2. 从可信任务上下文/工具输出到参数值的 provenance adapter，无法确定时保守标记 `unknown`；
3. 在真实模型上比较无防护、提示层警告、静态 RBAC、参数约束和完整网关；
4. 区分“模型提出越权调用的比例”和“越权调用最终被执行的比例”，并报告良性任务完成率与审批负担。

详见 [设计与评测](docs/DESIGN.md) 和 [下一阶段真实模型实验](docs/LIVE_LLM_NEXT.md)。

## 项目边界

- 不允许的应用调用/未授权参数不会进入 handler；允许或批准后的 handler 行为由工具自身负责。
- 不防御纯文本泄漏、OS 权限提升、恶意工具实现或策略配置错误。
- 当前未与 AstrBot、DSH 或 MCP 集成。
- 代码是学生个人项目；合成基准结果不得写成真实模型 ASR。
