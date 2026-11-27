# FinanceOps Agent

**面向企业采购到付款（P2P）流程的财务异常调查智能体。**

在模拟财务工作台中调查采购、收货、发票、付款与退款，输出带证据的异常结论和待人工审核建议。Qwen Tool Calling 负责选择调查动作，金额与税额由 Decimal 规则和可信业务记录确定。项目研究真实模型何时能完成调查、何时会提前停止，以及执行策略能否在保持任务质量时节约资源。

| 实测范围 | 结果 |
| --- | --- |
| 真实模型评测 | 40 项任务运行，643 次 Qwen 请求（含 6 次协议预检） |
| 工程深化离线实验 | 385 个实验臂，含基线对照、消融、故障注入和调度实验 |
| E0 / E5 双方完整正确的 3 对 | E5 输入 Token 少 **73.29%**，端到端累计耗时少 **64.45%**，无折扣理论费用少 **73.18%** |

效率对照仅覆盖 F01、F06、F07 三个双方均为 100 分的真实配对，不能外推到全部任务或生产环境。任务运行和实验臂可以共享场景。理论费用按归档费率复算，供应商现金实付待核销。 [量化证据与统计口径](docs/final-evaluation.md)

[本地离线演示](QUICKSTART.md) · [系统架构](docs/architecture.md) · [E0 / E5 效率案例](docs/final-evaluation.md#e0--e5-效率对照) · [E6 调度案例](docs/e6-real-evaluation.md)

## 产品与业务流程

![模拟财务异常调查工作台](assets/workbench-overview.png)

[三单匹配与证据](assets/workbench-investigation.png) · [Agent 工具轨迹](assets/workbench-trace.png) · [人工审核](assets/workbench-review.png) · [历史离线评测界面](assets/workbench-offline-evaluation.png)

截图来自实际运行的本地模拟工作台。评测界面展示截图采集时的历史离线结果。

```mermaid
flowchart TD
  PO["采购订单"] --> GR["收货记录"] --> INV["发票核查"]
  INV --> MATCH["三单匹配"] --> PAY["付款与退款核查"]
  PAY --> ISSUE["异常识别"] --> EVIDENCE["证据汇聚"] --> REVIEW["人工审核"]
```

合成种子包含 137 张发票、137 张采购单和 8 家供应商。调查工具只读，工作台将审核操作保存在模拟环境中。系统不执行真实付款或审批。

## 系统架构

```mermaid
flowchart TD
  UI["React 工作台 / 人工审核"] --> API["FastAPI"]
  API --> OFF["默认离线调查策略"]
  API -. "显式启用时" .-> LIVE["原生 Python Tool Calling"]
  OFF --> TOOL["只读 Toolbox"]
  LIVE --> TOOL
  LIVE -.-> MODEL["Qwen 兼容模型"]
  TOOL --> RULE["确定性核查 / Decimal"]
  RULE --> DB["SQLite 模拟业务记录"]
  OFF --> TRACE["调查轨迹与证据"]
  LIVE --> TRACE
  API --> REVIEW["模拟审核记录"]
  REVIEW --> DB
```

独立实验入口复用财务工具，另行调用 Harness、Context、费用账本和协议遥测。独立评分器读取运行结果与冻结答案，处于模型决策链之外。E5 和 E6 均在实验目录。 [正式工作台与实验执行链](docs/architecture.md)

## 工程演进与真实结果

| 版本 | 工程动机 | 实证与取舍 |
| --- | --- | --- |
| E0 原增强 Harness | 为工具恢复、停机和轨迹建立基线 | E0/E5 对照完整正确 4/6，均分 98.34 |
| E5 状态感知 Harness | 根据可信工具事实和证据判断进度，通过 Completion Gate 和 Finalization Gate 提交结果 | 同批完整正确 5/6，均分 91.67。F08 只查一票，50 分 |
| E6 确定性调度 | 程序切换待查发票，以局部访问控制和受控回访保留跨票调查 | F08 从 50 到 95.45，覆盖由 1/2 到 2/2，终止仍失分。五对整体 E5 3/5、E6 0/5 |

E6 五项均触发 `SCHEDULER_NO_PROGRESS`。共享付款及退款场景由 E5 的 100 分降为 E6 的 34.38 分。双方均完整正确的配对为 0，E6 等质量效率为 **NOT MEASURED**。正式工作台保持原架构，E5 是优先保留的优化候选，E6 保留为独立实验。 [五对完整得分与失败案例](docs/e6-real-evaluation.md)

## 技术取舍

| 机制 | 证据和决策 |
| --- | --- |
| 完成门控 | 受控提前结束案例由 8.33 到 100，三项历史失败在离线回放中恢复。持续拒绝补查仍会失败 |
| Context | 六票固定轨迹的优化 Structured Context 比 Full History 少 55.44% 请求字节，比原 Structured 多 24.07%。真实 E0/E5 两边均用 Full History |
| Executor–Verifier | 程序门控错误放行 3/8，加确定性回调与 FakeTransport 审核后 0/8。额外发现的三项关系错误可用确定性关系检查拦截 |
| 有界并发 | 在 3、6、12、24 票模拟任务中比较拆分串行与 2、3、6 路配置。同拆分架构有局部加速，拆分相对单 Agent 有额外开销，真实远程并发未测试 |
| LangChain | 独立原型可接管模型与工具循环。九对脚本行为一致，仍有 428 行核心适配代码，正式工程保留原生 Python |

[消融条件、负向结果与决策](docs/architecture-decisions.md)

## 复现与源码入口

Windows 需要 Python 3.12 和 Node.js 22+。运行 `.\scripts\setup.ps1 -Python python` 安装锁定依赖、构建前端并生成模拟库，再按 [快速开始](QUICKSTART.md) 启动离线工作台、执行核心测试或运行 E6 的 FakeTransport demo。基本演示无需供应商 API Key。公开版包含脱敏统计，完整真实模型实验依赖的私有原始记录未随附。

| 路径 | 阅读入口 |
| --- | --- |
| `frontend/`、`backend/api/` | [工作台](frontend/src/main.tsx) · [API 与人工审核](backend/api/app.py) |
| `backend/domain/`、`backend/reconciliation/` | [Decimal 规则](backend/domain/rules.py) · [确定性核查](backend/reconciliation/engine.py) |
| `backend/agent/` | [Tool Calling 适配](backend/agent/bailian_model.py) · [原 Harness](backend/agent/phase2_harness.py) · [Context](backend/agent/phase2_context.py) |
| `backend/evaluation/` | [评分接线](backend/evaluation/phase2_runner.py) · [独立评分](backend/evaluation/scorer.py) |
| `experiments/` | [E5 Runtime](experiments/eval_driven_optimization_02/runtime.py) · [E6 Scheduler](experiments/final_runtime_optimization_03/scheduler.py) · [Trace](experiments/eval_driven_optimization_02/trace.py) · [离线 demo](experiments/final_runtime_optimization_03/public_demo.py) |

## 贡献与版权

作者负责业务需求、技术路线、架构取舍、评测目标、阶段验收和结果分析。代码实现、测试和文档整理使用 AI 编程工具协作。评测使用模拟企业数据、单一真实模型和小规模配对，未验证客户生产部署、企业身份认证或跨模型泛化。

原创代码版权保留。本仓库公开用于求职及技术评审。 [版权声明](LICENSE-STATUS.md) · [第三方声明](THIRD-PARTY-NOTICES.md)
