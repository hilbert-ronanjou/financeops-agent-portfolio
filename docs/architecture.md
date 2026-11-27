# 系统架构与源码导航

## 正式工作台

```mermaid
flowchart TD
  UI["React / TypeScript"] --> API["FastAPI / 模拟角色"]
  API --> OFF["默认离线调查"]
  API -. 显式启用 .-> LOOP["原生 Python Tool Calling"]
  LOOP -.-> QWEN["Qwen 兼容接口"]
  OFF --> TOOLS["只读 Toolbox"]
  LOOP --> TOOLS
  TOOLS --> RULE["三单匹配 / Decimal 财务核查"]
  RULE --> DB["SQLite 模拟业务记录"]
  OFF --> TRACE["运行轨迹与证据"]
  LOOP --> TRACE
  API --> REVIEW["人工审核与审计"]
  REVIEW --> DB
```

API 分别调用离线运行时或显式开启的模型运行时。启动本地工作台无需模型密钥。模拟审核和运行状态由工作台保存，调查工具仅查询业务源数据。

## 独立工程实验

```mermaid
flowchart TD
  TASK["冻结任务 / 数据 / 全局授权"] --> RUN["独立实验入口"]
  RUN --> HARNESS["原 Harness / E5 / E6 候选"]
  HARNESS --> CTX["Context 构造及原生消息配对"]
  CTX --> PROVIDER["受控 Qwen Provider 或离线替身"]
  PROVIDER --> BILLING["真实请求预约与结算"]
  HARNESS --> TOOL["只读工具 / 可信业务观察"]
  TOOL --> HARNESS
  HARNESS --> RESULT["提交终止状态与结果"]
  HARNESS --> TRACE["Trace 与协议脱敏遥测"]
  RESULT --> SCORER["独立评分"]
  ANSWERS["独立评分答案"] --> SCORER
```

展示的是已使用的实验能力，工作台与实验入口各自运行。评分器消费已完成或失败的调查结果，评分答案不进入 Harness、Context 或模型请求。

| 组件 | 源码 |
| --- | --- |
| 工作台、角色与业务 API | [React](../frontend/src/main.tsx) · [FastAPI](../backend/api/app.py) |
| 默认离线策略与显式模型入口 | [离线](../backend/agent/runtime.py) · [模型循环](../backend/agent/model_runtime.py) |
| Decimal 三单匹配与只读工具 | [规则](../backend/domain/rules.py) · [核查引擎](../backend/reconciliation/engine.py) · [Toolbox](../backend/agent/tools.py) |
| 消息、权限、Context | [模型协议](../backend/agent/bailian_model.py) · [Harness](../backend/agent/phase2_harness.py) · [Context](../backend/agent/phase2_context.py) |
| 可信状态、完成和终止 | [可信状态](../experiments/eval_driven_optimization_01/state.py) · [E5](../experiments/eval_driven_optimization_02/runtime.py) · [提交检查](../experiments/eval_driven_optimization_02/finalization.py) |
| E6 局部调度 | [状态机与实验边界](runtime-e6.md) · [Scheduler](../experiments/final_runtime_optimization_03/scheduler.py) |
| 费用、轨迹与独立评分 | [账本](../backend/agent/billing.py) · [受控 Provider](../backend/agent/controlled_provider.py) · [Trace](../experiments/eval_driven_optimization_02/trace.py) · [评分](../backend/evaluation/phase2_runner.py) |

[技术取舍](architecture-decisions.md) · [本地运行](../QUICKSTART.md)
