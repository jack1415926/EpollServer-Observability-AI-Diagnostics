# 项目文档导航

更新于 2026-12-02。以下目录覆盖仓库跟踪的 Markdown，并连接源码基线、语料清单与验收摘要。本机原始产物位置见对应实验。

## 项目入口

| 要查什么 | 从哪里开始 |
|---|---|
| 项目能力与构建 | [README](../README.md) |
| 当前进度与停止条件 | [当前状态](CURRENT_STATUS.md) |
| 接手顺序与证据复用 | [会话交接](SESSION_HANDOFF.md) |
| 性能候选与进度 | [性能路线](PERFORMANCE_ROADMAP.md) |
| 需求取舍与当批授权 | [实施决策](DECISIONS.md) |
| 开发与验收 | [项目开发指引](../AGENTS.md)、[开发流程](DEVELOPMENT_WORKFLOW.md)、[问题与修复记录](DEVELOPMENT_ISSUES.md) |

先查当前状态，再按专题找到实现契约和验收记录。带日期的阶段结论、配置和「下一步」属于各自批次。功能范围以当前需求与已确认决策为准。

## TCP、监控与实验

| 专题 | 契约与用法 | 阶段与验收 |
|---|---|---|
| TCP 业务与本地数据库 | [业务 MySQL、协议与 Cache-Aside](../sql/README.md) | [阶段 0 基线方法](STAGE_0_BASELINE.md)、[Linux 基线结果](BASELINE_RESULTS_2026-10-23.md) |
| Master、Worker 与 CLI | [Worker 快照](STAGE_1_WORKER_SNAPSHOT.md)、[Master 名单](STAGE_1_MASTER_MEMBERSHIP.md) | [阶段 1 汇总与验收](STAGE_1_COMPLETION.md) |
| HTTP、Web 与实验 | [独立 Drogon 与接口](STAGE_2_HTTP_MONITOR.md)、[Web、导入、比较与独立监控表](STAGE_3_WEB_EXPERIMENTS.md) | 构建、真实数据和集成命令见对应阶段 |
| 事件 | [规则、恢复、建表、API 与页面](STAGE_4_EVENTS.md) | 私有库与真实 Worker 暂停、恢复实验见阶段 4 |
| 运行观测 | [CPU/RSS](T7_WORKER_RESOURCES.md)、[主动 TCP Ping](TCP_ACTIVE_PROBE.md)、[请求计数与速率](T7_REQUEST_COUNTERS.md)、[计时直方图](T7_REQUEST_TIMINGS.md) | [资源](../evaluation/t7_resources/acceptance.json)、[探测](../evaluation/tcp_probe_20261031/acceptance.json)、[计数](../evaluation/request_counters_20261101/acceptance.json)、[计时](../evaluation/request_timings_20261101/acceptance.json)、[Redis 调用计时](../evaluation/redis_rate_limit_timing_20261101/acceptance.json) |

## 性能对照

先读[性能优化主线](PERFORMANCE_ROADMAP.md#性能优化主线)，了解每一阶段的瓶颈、排查、取舍和同批 QPS 变化。

| 专题 | 入口与相关批次 |
|---|---|
| 监控开销与压测方法 | [旧九轮](MONITOR_OVERHEAD.md)、[分项探索](MONITOR_OVERHEAD_DIAGNOSIS.md)、[均衡连接、容差和正式开销验收](BALANCED_WORKER_BENCHMARK.md#新方法正式结果) |
| O2 与发送路径 | [O0/O2](OPTIMIZATION_BUILD_COMPARISON.md)、[热点](TCP_HOTSPOTS.md)、[发送空通知](SEND_QUEUE_OPTIMIZATION.md)、[按连接拆锁](CONNECTION_LOCK_OPTIMIZATION.md)、[直接发送试验](SEND_INLINE_OPTIMIZATION.md)及其[回退分析](SEND_INLINE_ANALYSIS.md) |
| 业务线程 | [120 与 8 线程对照](THREAD_COUNT_COMPARISON.md)、[公共配置筛选](THREAD_COMMON_CONFIGURATION.md)、[自适应队列锁试验](ADAPTIVE_MUTEX_TRIAL.md) |
| Redis 同步准入 | [限流开关对照](REDIS_RATE_LIMIT_COMPARISON.md)、[脚本缓存与独立重测](REDIS_SCRIPT_CACHE_OPTIMIZATION.md)、[连接池大小对照](REDIS_POOL_COMPARISON.md)及其[临时采样源码](../evaluation/redis_pool_20261102/diagnostic_source/README.md) |
| Redis 异步准入 | [固定 I/O、Submit、回调、批量入队和停止契约](REDIS_ASYNC_PING.md)、[三模式短对照](REDIS_ASYNC_QPS_SHORT.md)、[旧协作流水线](REDIS_PIPELINE_TRIAL.md)及其[试验计划和补丁索引](../evaluation/redis_pipeline_trial_20261102/README.md)、[协程与事件循环提交对照](PING_COROUTINE_TRIAL.md) |
| 本机容量 | [两道额度提高到 192 的复测](BALANCED_WORKER_BENCHMARK.md#redis-待处理上限提高到-192-后的并发复测)、[非阻塞客户端四档同批复核](BALANCED_WORKER_BENCHMARK.md#四档容量筛选与同批复核)、[早期 4/8/12 CPU 容量](PEAK_QPS_CAPACITY.md)、[600 并发起跑方式](BALANCED_WORKER_BENCHMARK.md#600-并发起跑方式对照)、[400 并发纯 Ping 批量入队对照](BALANCED_WORKER_BENCHMARK.md#redis-成功回复续处理批量入队)、[混合负载与默认值](BALANCED_WORKER_BENCHMARK.md#批量入队默认值的混合负载验收) |

各报告链接到对应 [evaluation 历史摘要](../evaluation/)。12 月容量、热点和批量入队的仓库内证据见均衡压测报告，逐轮原始结果在该报告列出的本机 `artifacts/`。比较时核对构建、Redis 模式、负载、CPU 共享、监控、计时窗口和样本口径。已提交的验收摘要保留测量时的路径、哈希、结果与资源身份。

## 只读诊断与知识来源

| 专题 | 文档 |
|---|---|
| 服务与当前上限 | [阶段 5 构建、工具、任务与页面](STAGE_5_DIAGNOSIS.md)、[可取证的覆盖范围](DIAGNOSIS_COVERAGE.md)、[T1～T12 状态](RAG_DIAGNOSIS_TODO.md)、[诊断问题索引](RAG_DIAGNOSIS_TODO.md#首批问题索引-o1o8) |
| 路由、输出与证据校验 | [按问题取证](DIAGNOSIS_ROUTING.md)、[原生 Responses 输出](DIAGNOSIS_RESPONSES_JSON_SCHEMA.md)、[旧 Strict 函数方案](DIAGNOSIS_STRUCTURED_OUTPUT.md)、[T11/T12 证据策略](DIAGNOSIS_EVIDENCE_POLICY.md)、[T11/T12 收尾](DIAGNOSIS_EVIDENCE_POLICY.md#2026-10-28-收尾复核)、[路由补测](DIAGNOSIS_ROUTING.md#2026-10-26-路由上线前验证) |
| 语料、资料与案例 | [前批知识输入](DIAGNOSIS_BATCH2_INPUTS.md)、[T4 分层](DIAGNOSIS_CORPUS_LAYERS.md)、[T5 首个资料主题](DIAGNOSIS_KNOWLEDGE_T5.md)、[Worker 暂停案例](DIAGNOSIS_WORKER_STOP_CASE.md) |
| 历史质量评测 | [首批问题矩阵](DIAGNOSIS_QUALITY_MATRIX.md)、[首批测量](DIAGNOSIS_QUALITY_BASELINE.md)、[v1 评测方法](DIAGNOSIS_EVALUATION.md)、[T3 基线](DIAGNOSIS_BASELINE_V1.md)、[Recall 漏计与真实缺口](DIAGNOSIS_RETRIEVAL_AUDIT.md) |
| 当前分层语料与观测闭包 | [语料审阅清单](../diagnosis/corpus_policy.json)、[固定观测契约](../diagnosis/observation_contracts.json)、一手资料摘要 [进程状态](knowledge/LINUX_PROC_STATE.md)、[信号](knowledge/LINUX_SIGNALS.md)、[等待状态](knowledge/LINUX_WAIT_STATE.md) |
| 显式访问的知识卡片 | [catalog 清单](../diagnosis/knowledge/catalog.json)、[运行态](../diagnosis/knowledge/runtime_contract.md)、[事件](../diagnosis/knowledge/event_contract.md)、[实验](../diagnosis/knowledge/experiment_contract.md)、[Linux 进程](../diagnosis/knowledge/linux_process.md)、[I/O 与下游](../diagnosis/knowledge/io_and_downstream.md)、[历史案例](../diagnosis/knowledge/confirmed_cases.md) |

已审阅来源变动后，核对其分层、章节和行号，再更新语料审阅元数据。索引包含对应策略和来源版本，重建及质量复测按 [阶段 5 的验收入口](STAGE_5_DIAGNOSIS.md#分层验收)单独安排。

## 历史与上游

- 本项目历史包括[原始规划](PROJECT_PLAN_V1.0_ORIGINAL.md)、[源码基线](SOURCE_BASELINE.json)、[main 合并记录](MAIN_MERGE_2026-10-29.md)和[上次文档整理验收](../evaluation/documentation_20261103/acceptance.json)。
- 上游项目背景包括[当时的进度](upstream/CURRENT_STATUS_AND_NEXT_STEPS.md)、[仓库约定](upstream/EPOLL_REPOSITORY_GUIDELINES.md)、[学习笔记](upstream/EPOLL_SERVER_LearningNotes.md)、[优化路线](upstream/OPTIMIZATION_AND_AGENT_ROADMAP.md)和[历史问题](upstream/问题.md)。
- 上游实现与验证包括[代码审查](upstream/code-review-2026-07-06.md)、[性能验证](upstream/PERFORMANCE_VALIDATION.md)、[性能排查](upstream/PERFORMANCE_TROUBLESHOOTING.md)、[停机验证](upstream/SHUTDOWN_VALIDATION.md)、[Cache-Aside](upstream/Redis-Cache-Aside-issues-and-solutions.md)和[fork、连接与 epoll](upstream/Redis-fork-fd-share-vs-epoll-thundering-herd.md)。

### 旧文件名映射

| 原文件 | 合并后位置 |
|---|---|
| `REDIS_STREAM_STAGE1.md` | [固定 I/O 第一层历史验证](REDIS_ASYNC_PING.md#stage1-history) |
| `REDIS_STREAM_SUBMIT.md` | [Count 与 Submit 契约](REDIS_ASYNC_PING.md#submit-contract) |
| `REDIS_PIPELINE_DESIGN_REVIEW.md` | [旧协作方案结构复核](REDIS_PIPELINE_TRIAL.md#design-review) |
| `DIAGNOSIS_OPTIMIZATION_BACKLOG.md` | [首批问题索引 O1～O8](RAG_DIAGNOSIS_TODO.md#首批问题索引-o1o8) |
| `DIAGNOSIS_T11_T12_CLOSURE.md` | [2026-10-28 收尾复核](DIAGNOSIS_EVIDENCE_POLICY.md#2026-10-28-收尾复核) |
| `DIAGNOSIS_VERIFICATION_AUDIT.md` | [2026-10-26 路由补测](DIAGNOSIS_ROUTING.md#2026-10-26-路由上线前验证) |

旧验收 JSON 的文档路径和 SHA 对应各自批次。2026-11-03 合并前的本机快照位于 `artifacts/docs-publication-20261103/before/`。
