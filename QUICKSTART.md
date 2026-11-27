# Windows 本地离线演示

需要 Python 3.12（宿主 pip 支持 `--python`）和 Node.js 22+。本地验证使用 Python 3.12.14、Node 26.13.0 和 Chrome。首次安装需要可访问对应软件包源或完整本地缓存。

在候选根目录运行。

```powershell
.\scripts\setup.ps1 -Python python
$env:FINANCEOPS_LLM_ENABLED = 'false'
.\scripts\start.ps1
```

安装脚本创建虚拟环境，安装 `requirements.lock.txt`，用 `npm ci` 安装 `frontend/package-lock.json`，构建静态前端并初始化种子。启动脚本用 FastAPI 同源提供 API 与前端。

| 步骤 | 操作 |
| --- | --- |
| 财务总览 | 打开 `http://127.0.0.1:8000`。 |
| 异常调查 | 选择异常调查，搜索模拟发票 `HC26-00003-INV`，检查单据与证据。 |
| 离线 Agent | 点击“发起 Agent 调查”，查看 `OFFLINE_POLICY` 轨迹。 |
| 审核边界 | 点击“人工审核”，查看待审建议。模拟角色通过本地 API 头区分，页面无需账户。 |
| 独立评分 | 打开“工程评测”，运行 T03，查看该模拟任务的开发评分。 |

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_price_tolerance.py tests/test_financeops.py::test_source_database_guard
```

需要单独重建模拟库时，在启动前设置 `$env:FINANCEOPS_DB = 'sqlite:///./demo.db'`，再运行 `.\.venv\Scripts\python.exe -m backend.data.seed`。开发模式可另开终端执行 `npm.cmd --prefix frontend run dev`，API 保持在 8000。锁依赖无法安装时检查解释器、包源和缓存。Phase 2 面板默认没有本地 Mock 归档，历史结果见 [已审计摘要](docs/public-evaluation-summary.md)。

完成依赖安装后，可单独运行确定性调度示例。这条命令生成临时模拟库、调用 FakeTransport 并输出调查终止状态。

```powershell
.\.venv\Scripts\python.exe -B -m experiments.final_runtime_optimization_03.public_demo
```

真实协议预检、原始轨迹和账户结算从公开候选中排除。 [公开可复核数据](docs/final-evaluation.md)

该候选交付本地离线入口。容器实际运行与生产认证均不在此验证范围内。
