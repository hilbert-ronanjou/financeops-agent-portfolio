# E6 Runtime 候选与确定性任务调度

## 业务流和架构

采购单 → 收货 → 发票 → 付款与退款 → 证据汇聚 → 待人工审核。

```mermaid
flowchart TD
    T[授权任务及业务关系] --> K[单 Agent 与 Full History]
    K --> P[原生消息解析及全局作用域校验]
    P --> S[E6 局部调度检查]
    S -->|当前对象或受控关系读取| W[原只读工具进程]
    S -->|局部拒绝| F[原参数配对反馈]
    F --> K
    W --> O[可信状态与证据索引]
    O --> K
    O --> C[原完成门控与全局汇聚]
    C --> R[提交业务终止状态]
    R --> V[离线独立评分]
```

```mermaid
stateDiagram-v2
    [*] --> Pending
    Pending --> Active: 选择队列首个未查对象
    Active --> Investigated: 可信身份与核查事实齐备
    Active --> EvidenceGap: 已核查并确认客观缺证
    Investigated --> Active: 队列选择另一对象
    EvidenceGap --> Active: 队列选择另一对象
    Active --> LocalStop: 连续局部拒绝超限
    Active --> SafetyStop: 全局越权或协议异常
    Investigated --> GlobalCheck: 队列已调查
    EvidenceGap --> GlobalCheck: 队列已调查
```

E6 只改变调度接线。已授权但偏离当前对象的请求会留下原名称与参数，工具未派发。可信共享关系可放行少量边界内回读，最后按原证据和金额进行全局汇聚。安全协议先于局部调度，原财务和评分代码共享。

## 脱敏案例

归档的真实失败中，E5 在第一张模拟发票上调用八次工具，未调查第二张。固定离线回放保留原八个请求动作作为输入。E6 派发前四次，完成第一票必要核查后切换，随后三次错误对象请求均被局部拦截，第四个历史尾部动作未请求。原 E5 和固定回放 E6 都保留 50 分。

使用接受程序调度或 E5 切换提示的同一确定性替身，E5 和 E6 均获 100 分，模型替身请求分别为 10 次和 7 次。随后真实 E6 在 F08 查到第二张发票的可信证据，但在队列清空后因局部拒绝终止，取得 95.45 分。五个真实 E6 样本均未完整正确。 [完整真实结果](e6-real-evaluation.md)

## 离线复现

按 [快速开始](../QUICKSTART.md) 安装原依赖。仅复现 E6 时，无需启动 Web 服务。

```powershell
.\.venv\Scripts\python.exe -B -m experiments.final_runtime_optimization_03.public_demo
.\.venv\Scripts\python.exe -B -m pytest -q tests/test_price_tolerance.py tests/test_financeops.py::test_source_database_guard
```

第一条命令生成两张新的模拟发票，使用同一运行时、五次 FakeTransport 模型请求及四次只读工具派发，输出待审核状态。模拟源与账本位于临时目录，退出时清理。网络发送在实验作用域禁用。候选提供可审查实现和独立 demo，历史冻结库、原始 Trace、私有账本及账户回执留在内部审计工作区。

[E6 调度器](../experiments/final_runtime_optimization_03/scheduler.py) · [E6 本地接线](../experiments/final_runtime_optimization_03/adapter.py) · [独立 demo](../experiments/final_runtime_optimization_03/public_demo.py)

[最终真实评测摘要](e6-real-evaluation.md) · [简历证据与边界](e6-resume-evidence.md)
