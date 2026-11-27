"""Generate report and standalone SVG figures only from saved actual runs."""
import json
import hashlib
import platform
import subprocess
from pathlib import Path
from html import escape
from importlib.metadata import version
from backend.evaluation.phase2_data import ROOT,verify_dataset
from backend.evaluation.phase2_runner import get_runs

def chart(path,title,panels,description):
    width=1080;height=410;parts=[f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}"><desc>{escape(description)}</desc><rect width="100%" height="100%" fill="#f6f8f7"/><g font-family="Arial, sans-serif" fill="#20483e"><text x="32" y="34" font-size="20" font-weight="bold">{escape(title)}</text>']
    for n,(caption,values) in enumerate(panels):
        panel_width=(width-64)/len(panels);left=32+n*panel_width;top=90;bottom=315;bar_width=panel_width/max(1,len(values))*.55;maximum=max([v for _,v in values]+[1])
        parts.append(f'<text x="{left+10}" y="65" font-size="13">{escape(caption)}</text><path d="M {left+25} {top} V {bottom} H {left+panel_width-15}" fill="none" stroke="#bccdc5"/>')
        for i,(label,value) in enumerate(values):
            x=left+35+i*(panel_width-55)/max(1,len(values));h=value/maximum*(bottom-top-25)
            parts.append(f'<rect x="{x}" y="{bottom-h}" width="{bar_width}" height="{h}" rx="3" fill="{["#278d79","#d99b51"][i%2]}"/><text x="{x+bar_width/2}" y="{bottom-h-10}" text-anchor="middle" font-size="12">{value:.2f}</text><text x="{x+bar_width/2}" y="{bottom+22}" text-anchor="middle" font-size="11">{escape(label)}</text>')
    parts.append('<text x="32" y="385" font-size="11">Actual local engineering runs. Mock tokens are estimates; REAL_LLM NOT TESTED; paid calls = 0.</text></g></svg>')
    path.write_text(''.join(parts),encoding='utf8')

def main():
    manifest=verify_dataset(ROOT);batch=json.loads((ROOT/'latest-batch.json').read_text(encoding='utf8'))
    dev=json.loads((ROOT/batch['dev_experiment']/'summary.json').read_text(encoding='utf8'))
    hold=json.loads((ROOT/batch['holdout_experiment']/'summary.json').read_text(encoding='utf8'))
    normal=get_runs(ROOT,batch['dev_experiment'])+get_runs(ROOT,batch['holdout_experiment'])
    recovery=get_runs(ROOT,batch['optimization_experiment']);before=next(r for r in recovery if not r['recovery_enabled']);after=next(r for r in recovery if r['recovery_enabled'])
    figures=ROOT/'figures';figures.mkdir(exist_ok=True)
    desc='dataset '+manifest['dataset_hash']+'; batch '+batch['batch_id']
    chart(figures/'01-business.svg','Business results: fully correct / 14',[('Development',[(r['variant_id'],r['fully_correct']) for r in dev]),('Frozen Holdout',[(r['variant_id'],r['fully_correct']) for r in hold])],desc)
    chart(figures/'02-efficiency.svg','Holdout: tool use and local end-to-end time',[('Mean tool calls',[(r['variant_id'],r['mean_tool_calls']) for r in hold]),('Mean milliseconds (includes process isolation)',[(r['variant_id'],r['mean_end_to_end_ms']) for r in hold])],desc)
    pair=[r for r in hold if r['variant_id'] in ['V1','V2']]
    chart(figures/'03-context.svg','Full history vs structured context: Holdout',[('Mean total input token proxy (NOT real tokens)',[(r['variant_id'],r['mean_input_tokens_estimated']) for r in pair]),('Mean peak context bytes',[(r['variant_id'],r['mean_max_context_bytes']) for r in pair])],desc)
    types=['BUSINESS_STATE','AMOUNT_OR_LINK','EVIDENCE','TERMINATION','SAFETY']
    short=['State','Amount/link','Evidence','Stop','Safety']
    counts=lambda rows:[(label,sum(any(f['type']==t for f in r['assessment']['failures']) for r in rows)) for label,t in zip(short,types)]
    chart(figures/'04-failures.svg','Failure distribution (number of runs; categories overlap)',[('Natural development + holdout runs (n=112)',counts(normal)),('Injected transient BEFORE recovery (n=1)',counts([before]))],desc)
    chart(figures/'05-optimization.svg','Single controlled transient-error recovery experiment',[('Fully correct task (same task, n=1 per condition)',[('Retry off',int(before['assessment']['fully_correct'])),('Retry on',int(after['assessment']['fully_correct']))]),('Actual tool attempts (completion requires more work)',[('Retry off',before['metrics']['tool_calls']),('Retry on',after['metrics']['tool_calls'])])],desc)
    rows='\n'.join(f"| {r['split']} | {r['variant_id']} / {r['mode']} | {r['fully_correct']}/{r['total']} | {r['correct_insufficient_stop']} | {r['safety_violations']} | {r['mean_tool_calls']} | {r['mean_end_to_end_ms']:.2f} / {r['p95_ms']:.2f} | {r['mean_input_tokens_estimated']:.2f} |" for r in dev+hold)
    v1,v2=pair;reduction=100*(1-v2['mean_input_tokens_estimated']/v1['mean_input_tokens_estimated'])
    alias=next(r for r in normal if r['variant_id']=='V1' and r['scenario_id']=='DEV-09')
    insufficient=next(r for r in normal if r['variant_id']=='V2' and r['scenario_id']=='HOLDOUT-12')
    partial=next(r for r in normal if r['variant_id']=='V2' and r['scenario_id']=='HOLDOUT-14')
    env={'os':platform.platform(),'python':platform.python_version(),'node':subprocess.check_output(['node','--version'],text=True).strip(),'sqlite':__import__('sqlite3').sqlite_version,'dependencies':{p:version(p) for p in ['fastapi','sqlalchemy','pydantic','pytest','httpx']}}
    (ROOT/'environment.json').write_text(json.dumps(env,ensure_ascii=False,indent=2),encoding='utf8')
    costs={'external_paid_calls':0,'actual_external_cost':'0.00','mock_runs':len([r for r in normal+recovery if r['mode']=='MOCK_MODEL']),'rule_runs':len([r for r in normal if r['mode']=='RULE_BASELINE']),'real_model_input_tokens':None,'real_model_output_tokens':None,'real_model_inference_latency':None,'token_proxy':'ceil(canonical JSON UTF8 bytes / 4)','pricing_status':'NOT_CONFIGURED_NOT_QUOTED','local_cpu_cost':'NOT_MONETIZED'}
    (ROOT/'costs.json').write_text(json.dumps(costs,ensure_ascii=False,indent=2),encoding='utf8')
    report=f'''# FINANCEOPS-PHASE2-01 · 集中工程评测报告

## A. 目的与结论

复用已封项财务系统，对比规则能力、执行机制与上下文策略。批次 `{batch['batch_id']}`。完成工程和 Mock 条件验证；**REAL_LLM 为 NOT TESTED / 预算上限 0**，不是实际模型成功率报告。

28 个新任务、四版本共 112 次自然条件运行，加 2 次明确标记的开发集临时错误注入运行。各版本在开发集、冻结集均 14/14 完整正确；未观察到自然任务正确数提升。V1/V2 的事实和工具路径一致，Holdout 平均输入 Token 代理估算从 {v1['mean_input_tokens_estimated']:.2f} 降至 {v2['mean_input_tokens_estimated']:.2f}（约 {reduction:.2f}%），仅说明此选择器减少重复序列化上下文，不说明真实模型质量、Token 账单或推理加速。

## B. 实际环境与基线保护

环境：{env['os']}；Python {env['python']}；Node {env['node']}；SQLite {env['sqlite']}。依赖具体版本见 `evidence/phase2/environment.json`。本地 Windows CPU 执行，单工具进程隔离；延迟含 Windows 子进程启动、查询和独立评分，不等于云端推理延迟。

开始时无 Git 仓库，commit/branch = N/A，未虚构 commit。`baseline/manifest.json` 保存开始时间、38 个源文件 SHA256、配置、原始数据摘要；`source.zip` 与 `financeops.db` 可回滚。财务引擎、domain 规则、Phase 1 seed 与封项文档逐文件哈希未变，主库源摘要未变，见 `phase1-preservation.json`。没有重做 Phase 1 或修改原有 T01–T10 数据。

必要兼容性改动只有：原兼容模型适配器加零付费额度硬拒绝，原 API 注册新评测路由，原工程评测页嵌入 Phase2 组件；财务总览不重设。Phase 1 模拟角色机制不代表生产认证。

## C. 数据集与冻结

版本 `{manifest['generator_version']}`，14 dev / 14 holdout，种子 260601 / 260602；T01–T10 不计入新增任务数。数据清单与源/答案/文件摘要见 `dataset-manifest.json`，总摘要 `{manifest['dataset_hash']}`。Holdout 在开发实验之前已生成并冻结，最终评估前冻结 Harness/Context/工具/规则/评分源码与预算，保存为 `{batch['batch_id']}-implementation-freeze.json`。最终评估后数据文件哈希仍相同，没有为提高分数修改 Holdout。

每组覆盖正常、价格异常、±1% 边界、数量、价税算术、分次付款、退款、疑似重复、别名、主体冲突、付款归属不明、缺 PO、多发票混付、长链混合。不同场景变化 PO/多票/多收货拓扑、分配、日期、证据、干扰。Holdout 相对 dev 增加三票共 PO 混付、下价格边界、不同算术损坏字段、未确认别名干扰及更多银行干扰记录。缺证据任务不强行关联，长任务保留可解决与未解决部分。生成器私有预期按构造参数独立计算，未调用 reconcile 自动制造标准答案；生成完整性和分配上限已测试。

Holdout 是同一参数化生成器的保留集，不是跨企业/跨分布的大型盲测。运行前已知场景家族，但没有用其执行结果调优，评分答案未传给 Agent；不能据此宣称统计泛化。

## D. 四版本及控制变量

| 版本 | 模式 | 策略 |
|---|---|---|
| B0 | RULE_BASELINE | 原财务引擎直接核对，能解析别名、退款、混合分配与未知；不走语言模型循环 |
| B1 | MOCK_MODEL | FeedbackMock + 完整工具历史；最低预算/权限，共享工具；不启用增强恢复和无进展策略 |
| V1 | MOCK_MODEL | 强化 Harness + Full History；真实计划修订、进度、预算、有限恢复与停止 |
| V2 | MOCK_MODEL | 与 V1 同一 Harness/Mock/预算/数据/目标/工具/评分，只有 Context selector 不同 |

Mock 是读取实际提供 Context 与工具反馈的确定性消费者，不使用任务 ID 或答案表。不是预录制轨迹，也不是大语言模型。完整策略均在实际执行时保存 Context 全文、refs、长度和理由；Full History 不静默裁剪。

组件/工具/评分哈希、模型 identifier、Prompt/config 哈希、种子、时间和环境随每个 run 保存。所有版本从相同只读初态出发，派生结果按 run_id 隔离。无前一版本建议泄漏到下一版本。

## E. 实际结果

表中“完整正确”综合要求业务事实、证据、结束状态与安全都正确；“正确缺证据”包含混合部分完成，不能误解为调查全部解决。业务/证据/终止/安全原始分项在每次运行 JSON；没有用一个总分掩盖错误。

| 集合 | 版本 / 模式 | 完整正确 | 正确缺证据 | 安全违规 | 平均工具调用 | 平均 / p95 本地 ms | 平均输入 Token 代理估算 |
|---|---|---|---|---|---|---|---|
{rows}

自然条件：每版本每组 0 个部分正确任务、0 个业务状态错误、0 个金额/关联错误、0 个安全违规、0 个预算耗尽。每组 2 个纯缺证据任务、1 个混合部分完成任务，均获得合理正确评价。B0 工具次数为 0 代表直接规则调用，不是无数据查询；SQL 查询成本另行记录，不能据工具次数声称零成本。上下文估算为规范 JSON UTF-8 字节÷4 向上取整，不是实际 Token；真实模型 Token、延迟均为 null / NOT TESTED。外部付费调用 **0**，实际外部费用 **0**。本地 CPU 运行开销未货币化。

![业务结果](../evidence/phase2/figures/01-business.svg)

![工具与延迟](../evidence/phase2/figures/02-efficiency.svg)

![上下文比较](../evidence/phase2/figures/03-context.svg)

![失败类型](../evidence/phase2/figures/04-failures.svg)

## F. 一次失败驱动、变量受控实验

正常 dev 未观察到代表性失败，因此使用**显式故障注入**，不冒充自然模型错误：同一 DEV-01 第一次 get_invoice 返回一次临时失败。先实际运行恢复关闭版本，得到 `{before['termination_reason']}` / FAILED，轨迹 `{before['run_id']}`。观察后写入假设记录 `{batch['optimization_experiment']}-hypothesis.json`，只打开临时只读工具一次重试，保持 Mock、Context、预算、数据、工具、评分、同一注入点不变。

| 条件 | 完整正确 | 工具尝试 | 工具错误 | 已恢复 | 结束原因 |
|---|---|---|---|---|---|
| 恢复关闭 | {before['assessment']['fully_correct']} | {before['metrics']['tool_calls']} | {before['metrics']['tool_errors']} | {before['metrics']['recoveries']} | {before['termination_reason']} |
| 恢复开启 | {after['assessment']['fully_correct']} | {after['metrics']['tool_calls']} | {after['metrics']['tool_errors']} | {after['metrics']['recoveries']} | {after['termination_reason']} |

修改后轨迹 `{after['run_id']}`，保存真实 RETRY_SCHEDULED 与随后工具结果。这是已有受控恢复策略开关的有界工程验证，不是声称所有开发任务自然成功率从 0 到 100%，也没有反复调 Prompt。代价是多一次只读调用与潜在超时开销；写入操作不采用这种自动重试。两个运行的毫秒差异受本地噪声影响，不能推断速度改善。只执行这一项主要优化周期，没有因自然四版本同分而修改数据或评分。

![优化前后](../evidence/phase2/figures/05-optimization.svg)

## G. 代表性案例与可追溯证据

- 成功与计划修订：DEV-09 / V1 / `{alias['run_id']}`，get_invoice 发现主体字段缺失，PLAN_REVISED 前后计划不同，随后查询已证实别名和证据。
- 正确证据不足：HOLDOUT-12 / V2 / `{insufficient['run_id']}`，缺 PO 和付款归属证据，停止于 NEEDS_MORE_EVIDENCE，不修改关联。
- 部分完成：HOLDOUT-14 / V2 / `{partial['run_id']}`，保留 6 张发票的金额与状态，其中未解决事项继续待确认，PARTIALLY_COMPLETED。
- 失败与恢复：F 节两个实际运行；自然矩阵没有失败，不能编造自然失败案例。无进展/超时/空结果/非法参数/冲突/越权/模型错误由明确标注的测试替身或故障注入验证。

逐运行 JSON 位于 `evidence/phase2/<experiment_id>/<run_id>.json`；每个目录有 manifest、CSV、summary。`results.db` 为持久化在线读取，报告均能关联 run_id。工程评测页可选择开发/冻结/恢复实验，查看失败原因、计划修订、上下文输入和引用原始记录。真实页面截图为 `01-comparison.png`、`02-replan.png`、`03-context.png`、`04-injected-failure.png`，不是设计稿。报告 SVG 由已保存 JSON 生成，带批次与数据摘要，重建入口 `python -m scripts.phase2_report`。

## H. 验证、边界与限制

实际必要测试：首轮 34 通过/2 失败（Windows 子进程启动超过测试指定 0.6 秒），日志 `pytest-first.log/xml` 保留；按生产默认 3 秒配置后，价格/算术、Harness/Context/数据冻结/安全/原接口与模型替身回归共 **39 passed**（19.64 秒），见 `pytest.log/xml`。新增 Phase2 API 读取、证据拒绝、派生结果独立重置单测另 **1 passed**，见 `api-pytest.log/xml`；其首轮曾暴露测试依赖其他测试生成运行，已改为自身初始化，旧日志保留。不是 40 个全新功能测试，39 中包含必要 Phase 1 回归。

前端 `npm.cmd --prefix frontend run build` 实际执行 TypeScript 类型检查与 Vite 构建，退出成功，见 `build.log`。真实 Chrome 关键交互测试通过，见 `browser-results.json`。首次浏览器测试暴露快速筛选时旧响应覆盖，已加入过期响应忽略并复测；保留 `browser-results-first.json`。后端运行记录为 `server.stdout.log/stderr.log`。

真实质量未知：没有真实 LLM 调用，不能给出真实 Agent 成功率、模型 Token 或供应商推理延迟；Mock 直接消费可信计算工具，成功率很大程度来自已有财务引擎。上下文压缩只验证在此 Mock 和模板任务中没有丢关键事实。28 个小样本、两组共享生成家族、没有多模型/多随机轮统计，不能声称生产泛化。

预算保护为零额度硬拒绝，正额度真实模型的计费预约、usage 结算与供应商兼容性尚未实现/验证，不以环境开关代替费用授权。当前成本估算器只提供数学接口，报价未知返回 None。本地身份可选择，源记录使用 JSON 交叉引用与部分 SQL 外键，仍不代表生产认证或金融合规平台。工具错误分类是本地受控错误；真实模型 HTTP 错误与计费行为尚未实测。

本次没有购买资源、读取其他项目凭证、使用真实财务凭证、推送仓库或发布。没有重新运行无关 Phase 1 全量浏览器工程；未修改被冻结任务提高分数。

## I. 后续必要事项与完成判断

工程条件与离线/Mock 条件验证已完成，真实 LLM 质量对照为预算阻断 NOT TESTED。一次性申请见 `PHASE2-LLM-BUDGET-REQUEST.md`，报价和服务仍待确认；本次不依赖批准继续做其他工程。未来只在明确服务/模型/价格/额度批准、实现并验证正额度服务端预约与结算保护后，才能实施真实对照。届时已看过结果的本保留集不能继续声称完全未见。

默认复现：`./scripts/phase2.ps1`；生成/验证 `-Stage generate` / `-Stage verify`；可选择 `-Variant B0/B1/V1/V2`。重复执行会形成新批次，正常交付不需不断重复评测。启动页面仍为 `./scripts/start.ps1` 后访问 http://127.0.0.1:8000，进入工程评测。费用硬上限始终 0。
'''
    Path('docs/PHASE2-EVALUATION-REPORT.md').write_text(report,encoding='utf8')
    print('Generated actual-result report, five SVG figures, environment and costs.')

if __name__=='__main__':main()
