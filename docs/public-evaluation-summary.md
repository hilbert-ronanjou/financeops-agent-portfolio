# 真实模型发布摘要

**EVAL-01 · PUBLIC VERIFIED。** 北京百炼 `qwen3.8-flash` 在六个冻结场景进行 18 项正式运行，每种策略每场景一次。B1、V1、V2 完整正确分别为 5/6、4/6、2/6，合计 11/18。所有失败计入对照。

![六场景评分与实际输入 Token](../assets/real-evaluation.svg)

正式对照 326 次，另有 2 次预检。累计 328 次、1,980,725 Token。项目理论费用 ¥0.7157339，无折扣全价上界 ¥1.6171099，本地未决 ¥0，供应商实际应付 PENDING、云端预算余额 UNKNOWN。

V1 和 V2 的输入分别为 900,056 和 246,195，差幅 72.65%。项目理论费用差幅 61.02%。HOLDOUT-13 与 HOLDOUT-14 主导差幅，剩余四场景 V2 合计多用 12,092 个输入 Token。两种策略的正确率和调查完成进度不同。

发布汇总按最终封项审计计算。历史 Manifest 的部分计数字段沿用首段统计，最终有效组件按遥测版本叠加账户费用上界集成版本。原始运行、账本、账户证据与内审全文属于 INTERNAL ONLY。生产环境验证、跨模型泛化及等质效率结论属于 NOT VERIFIED。

[机器可读公开摘要](public-evaluation-summary.json) · [18 行图表数据](chart-data.csv) · [版本索引](component-version-index.md)
