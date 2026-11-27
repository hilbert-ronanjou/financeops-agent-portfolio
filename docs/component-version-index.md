# 组件版本索引

EVAL-02 · PUBLIC SANITIZED

SHA-256 为文件内容摘要。当前源码吻合表示在源工程复算，历史留存值来自封项记录。


## Phase 1 / 财务引擎

公开候选执行 21 项规则与源单保护测试。

| 组件 | SHA-256 | 核验口径 |
| --- | --- | --- |
| rules.py | `ed6f22bc189b51589e6d7bf0c4e7eb36b4eeb26739616e0cb54e1887a4c79144` | 当前源码吻合 |
| engine.py | `987b60240a2ef30cbcfb6cbe7ae68939020a2dbebcad93c3eb8af74eecfa960b` | 当前源码吻合 |
| seed.py | `905bbfbcb14a7a0c3ff3fda25de888858ff6688c7d909e94f562d4b96df73357` | 当前源码吻合 |

## Phase 2 / Mock Harness 与评分

开发集、冻结集各 14 项，B1/V1/V2 各 14/14。以下为当前参考源码。

| 组件 | SHA-256 | 核验口径 |
| --- | --- | --- |
| phase2_harness.py | `4d2ebf2c0e5307fb5d8d49766cb279da9f124db446bb16dd37ab939135b28efa` | 当前源码吻合 |
| phase2_context.py | `05dc99248dc7d88eff061f668a3fcfb528b202b88a56f5fea4dcfbb3072b1203` | 当前源码吻合 |
| phase2_runner.py | `64ff7141ec90229c3895cbac1f5fcfd4476900ad1524f9a2d5bc114a9ae31e74` | 当前源码吻合 |

## Phase 3 / Provider 与账本

当前参考组件。真实模型批次的分段摘要见后。

| 组件 | SHA-256 | 核验口径 |
| --- | --- | --- |
| controlled_provider.py | `2943c7f63c33552c97392bca191d064a5984031a79ce77b5530193702caf17cc` | 当前源码吻合 |
| billing.py | `291c251d4ddc4680a6023fa5ba23e16004808326f80b473b1891ec48d847e352` | 当前源码吻合 |
| bailian_profile.py | `c9ca214e199bcbc8db23c75881df00306ce9b893d2180ec7f489e6867d9b4503` | 当前源码吻合 |

## 首轮真实实验

2 次预检及 HOLDOUT-01/B1。

| 组件 | SHA-256 | 核验口径 |
| --- | --- | --- |
| rules.py | `ed6f22bc189b51589e6d7bf0c4e7eb36b4eeb26739616e0cb54e1887a4c79144` | 当前源码吻合 |
| engine.py | `987b60240a2ef30cbcfb6cbe7ae68939020a2dbebcad93c3eb8af74eecfa960b` | 当前源码吻合 |
| seed.py | `905bbfbcb14a7a0c3ff3fda25de888858ff6688c7d909e94f562d4b96df73357` | 当前源码吻合 |
| phase2_harness.py | `581c46d2d705b62a51acc6171de27cda91b8d419ed4f7d74774d7b9520de1b02` | 历史留存值 |
| phase2_context.py | `05dc99248dc7d88eff061f668a3fcfb528b202b88a56f5fea4dcfbb3072b1203` | 当前源码吻合 |
| phase2_runner.py | `64ff7141ec90229c3895cbac1f5fcfd4476900ad1524f9a2d5bc114a9ae31e74` | 当前源码吻合 |
| billing.py | `328245fd1d4e8549e3da84a1e526684aa7d40777ea92fc71aa1d678f434737a8` | 历史留存值 |
| controlled_provider.py | `aa9a1aabd0db12fb566f8d25f292edae15d3c0f5d6d83fd2624e7cd5878b591f` | 历史留存值 |
| 首轮真实执行入口 | `53febec6fa689f899b65dac3174acd983a934fbff13deeb5044f2a28780d7808` | 当前源码吻合 |
| bailian_model.py | `721dedb3b12c111e55b6d8e158084e78c9bd314bd3d8dc6048170d5b492b62e7` | 历史留存值 |
| bailian_profile.py | `c9ca214e199bcbc8db23c75881df00306ce9b893d2180ec7f489e6867d9b4503` | 当前源码吻合 |

## 首次续跑

随后 8 项，至 HOLDOUT-12/V2。

| 组件 | SHA-256 | 核验口径 |
| --- | --- | --- |
| rules.py | `ed6f22bc189b51589e6d7bf0c4e7eb36b4eeb26739616e0cb54e1887a4c79144` | 当前源码吻合 |
| engine.py | `987b60240a2ef30cbcfb6cbe7ae68939020a2dbebcad93c3eb8af74eecfa960b` | 当前源码吻合 |
| seed.py | `905bbfbcb14a7a0c3ff3fda25de888858ff6688c7d909e94f562d4b96df73357` | 当前源码吻合 |
| phase2_harness.py | `581c46d2d705b62a51acc6171de27cda91b8d419ed4f7d74774d7b9520de1b02` | 历史留存值 |
| phase2_context.py | `05dc99248dc7d88eff061f668a3fcfb528b202b88a56f5fea4dcfbb3072b1203` | 当前源码吻合 |
| phase2_runner.py | `64ff7141ec90229c3895cbac1f5fcfd4476900ad1524f9a2d5bc114a9ae31e74` | 当前源码吻合 |
| billing.py | `328245fd1d4e8549e3da84a1e526684aa7d40777ea92fc71aa1d678f434737a8` | 历史留存值 |
| controlled_provider.py | `aa9a1aabd0db12fb566f8d25f292edae15d3c0f5d6d83fd2624e7cd5878b591f` | 历史留存值 |
| 首轮真实执行入口 | `53febec6fa689f899b65dac3174acd983a934fbff13deeb5044f2a28780d7808` | 当前源码吻合 |
| bailian_model.py | `721dedb3b12c111e55b6d8e158084e78c9bd314bd3d8dc6048170d5b492b62e7` | 历史留存值 |
| bailian_profile.py | `c9ca214e199bcbc8db23c75881df00306ce9b893d2180ec7f489e6867d9b4503` | 当前源码吻合 |

## 脱敏遥测

52 项离线验收，其中 18 项执行差分。

| 组件 | SHA-256 | 核验口径 |
| --- | --- | --- |
| phase2_harness.py | `4d2ebf2c0e5307fb5d8d49766cb279da9f124db446bb16dd37ab939135b28efa` | 当前源码吻合 |
| controlled_provider.py | `2943c7f63c33552c97392bca191d064a5984031a79ce77b5530193702caf17cc` | 当前源码吻合 |
| bailian_model.py | `e6a48d38a009c5fc009d71ec6ac206cc0f75d291ee123aff5114d4edaabfe74f` | 当前源码吻合 |
| protocol_telemetry.py | `48948c1b8c573e2f607ced913ffcaab7d5ba3a8ca5f77599b781ec55d08f7478` | 当前源码吻合 |

## 账户保守费用上界

123 项离线验收，最终放行前 10 项检查。

| 组件 | SHA-256 | 核验口径 |
| --- | --- | --- |
| billing.py | `291c251d4ddc4680a6023fa5ba23e16004808326f80b473b1891ec48d847e352` | 当前源码吻合 |
| 账户上界校验 | `5ef9fe4b9bea52abac49fd65e80fa499244ef1b75ee634092379508a39cf10a4` | 当前源码吻合 |
| 最终续跑入口 | `ff03ab4a474cf679698f99dcd07aa1b8f5482736a74a4e20f9d37e6dd703bba2` | 当前源码吻合 |
| 账户上界离线验收程序 | `b187d59732cbfe53602a2e7a56c32d748c53ad80959baff18a44833626e93522` | 当前源码吻合 |

## 最终续跑

最后 9 项及 226 次关联遥测。

| 组件 | SHA-256 | 核验口径 |
| --- | --- | --- |
| rules.py | `ed6f22bc189b51589e6d7bf0c4e7eb36b4eeb26739616e0cb54e1887a4c79144` | 当前源码吻合 |
| engine.py | `987b60240a2ef30cbcfb6cbe7ae68939020a2dbebcad93c3eb8af74eecfa960b` | 当前源码吻合 |
| seed.py | `905bbfbcb14a7a0c3ff3fda25de888858ff6688c7d909e94f562d4b96df73357` | 当前源码吻合 |
| phase2_harness.py | `4d2ebf2c0e5307fb5d8d49766cb279da9f124db446bb16dd37ab939135b28efa` | 当前源码吻合 |
| phase2_context.py | `05dc99248dc7d88eff061f668a3fcfb528b202b88a56f5fea4dcfbb3072b1203` | 当前源码吻合 |
| phase2_runner.py | `64ff7141ec90229c3895cbac1f5fcfd4476900ad1524f9a2d5bc114a9ae31e74` | 当前源码吻合 |
| billing.py | `291c251d4ddc4680a6023fa5ba23e16004808326f80b473b1891ec48d847e352` | 当前源码吻合 |
| controlled_provider.py | `2943c7f63c33552c97392bca191d064a5984031a79ce77b5530193702caf17cc` | 当前源码吻合 |
| 首轮真实执行入口 | `53febec6fa689f899b65dac3174acd983a934fbff13deeb5044f2a28780d7808` | 当前源码吻合 |
| bailian_model.py | `e6a48d38a009c5fc009d71ec6ac206cc0f75d291ee123aff5114d4edaabfe74f` | 当前源码吻合 |
| bailian_profile.py | `c9ca214e199bcbc8db23c75881df00306ce9b893d2180ec7f489e6867d9b4503` | 当前源码吻合 |
| 首次续跑入口 | `309c60e052550a076a9d1652afeb7b674a318d5738ce4001dcff9b5a781f2371` | 当前源码吻合 |
| protocol_telemetry.py | `48948c1b8c573e2f607ced913ffcaab7d5ba3a8ca5f77599b781ec55d08f7478` | 当前源码吻合 |
| 账户上界校验 | `5ef9fe4b9bea52abac49fd65e80fa499244ef1b75ee634092379508a39cf10a4` | 当前源码吻合 |
| 最终续跑入口 | `ff03ab4a474cf679698f99dcd07aa1b8f5482736a74a4e20f9d37e6dd703bba2` | 当前源码吻合 |
| 账户上界离线验收程序 | `b187d59732cbfe53602a2e7a56c32d748c53ad80959baff18a44833626e93522` | 当前源码吻合 |
