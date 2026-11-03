# 文档导航与合并映射

更新：2026-11-03。当前事实、实现契约和历史验收分开维护，减少重复状态与互相冲突的“下一步”。

## 入口职责

| 文档 | 维护内容 |
|---|---|
| [README](../README.md) | 项目能力、最新代表数据、构建和导航 |
| [CURRENT_STATUS](CURRENT_STATUS.md) | 当前进度、限制、可选待办与停止条件，唯一优先级入口 |
| [SESSION_HANDOFF](SESSION_HANDOFF.md) | 接手阅读顺序、代码/证据位置、工作树和资源约束 |
| [PERFORMANCE_ROADMAP](PERFORMANCE_ROADMAP.md) | P1～P6完成范围、未做项和后续单因素候选 |
| [DECISIONS](DECISIONS.md) | 按日期保留授权/边界；早期“当前/下一步/未提交”只属于当批 |
| [开发流程](DEVELOPMENT_WORKFLOW.md)、[问题记录](DEVELOPMENT_ISSUES.md) | 实施顺序与生命周期规则、实际故障/修复及验证 |

## 本次合并

| 原文件 | 当前入口 | 合并内容 |
|---|---|---|
| `REDIS_STREAM_STAGE1.md` | [REDIS_ASYNC_PING：第一层历史验证](REDIS_ASYNC_PING.md#stage1-history) | 固定I/O机制、持续补发测试、单轮结果、故障与资源证据 |
| `REDIS_STREAM_SUBMIT.md` | [REDIS_ASYNC_PING：Count与Submit](REDIS_ASYNC_PING.md#submit-contract) | 自持有接口、回调/取消/拒绝边界；已实现的业务接线不再写为待办 |
| `REDIS_PIPELINE_DESIGN_REVIEW.md` | [REDIS_PIPELINE_TRIAL：结构复核](REDIS_PIPELINE_TRIAL.md#design-review) | 旧协作方案的问题、两层改进与后续落实 |

三个被合并的阶段文件不再单独维护，仓库内Markdown引用已迁移。合并后文档不会与旧验收JSON里的历史文档SHA相同；历史摘要的路径、哈希和测量结果保持原样，不用新文本重算或伪装成复测。合并前本地快照保留在忽略的artifacts/docs-publication-20261103/before/。

CURRENT_STATUS和SESSION_HANDOFF删除重复长时间线，独立实验仍各自保留：失败协作方案、异步三模式短对照、自适应锁撤回、CPU/并发容量测试的条件不同，不合并成同一组成绩。

## 功能契约

| 范围 | 文档 |
|---|---|
| 快照/身份/CLI | [Worker](STAGE_1_WORKER_SNAPSHOT.md)、[Master](STAGE_1_MASTER_MEMBERSHIP.md)、[阶段1收尾](STAGE_1_COMPLETION.md) |
| HTTP/Web/实验/事件 | [阶段2](STAGE_2_HTTP_MONITOR.md)、[阶段3](STAGE_3_WEB_EXPERIMENTS.md)、[阶段4](STAGE_4_EVENTS.md) |
| 诊断 | [阶段5](STAGE_5_DIAGNOSIS.md)、[路由](DIAGNOSIS_ROUTING.md)、[证据边界](DIAGNOSIS_EVIDENCE_POLICY.md)、[任务细项](RAG_DIAGNOSIS_TODO.md) |
| 业务观测 | [资源](T7_WORKER_RESOURCES.md)、[主动Ping](TCP_ACTIVE_PROBE.md)、[请求计数](T7_REQUEST_COUNTERS.md)、[耗时](T7_REQUEST_TIMINGS.md) |
| Redis准入 | [脚本缓存](REDIS_SCRIPT_CACHE_OPTIMIZATION.md)、[连接池](REDIS_POOL_COMPARISON.md)、[固定I/O/异步](REDIS_ASYNC_PING.md) |

## 实验与历史资料

[性能路线](PERFORMANCE_ROADMAP.md)链接各性能批次，evaluation保存脱敏摘要；原始日志/二进制/临时配置只在本地artifacts，不是新克隆的构建依赖。[原始规划](PROJECT_PLAN_V1.0_ORIGINAL.md)、docs/upstream及旧阶段报告保留当时边界，不能覆盖当前状态。

诊断语料中的契约与进度仍分层；文档更新需同步审阅哈希/来源定位。这个整理不等于重建索引或新的诊断质量验收，旧索引应按来源版本单独处理。
