# 当前状态与待办

更新：2026-12-03。本页是统一进度与优先级入口；以[已确认决策](DECISIONS.md)和当前需求为准。具体契约、命令和历史证据见[文档导航](DOCUMENTATION_GUIDE.md)，新会话见[接续说明](SESSION_HANDOFF.md)。

## 当前结论与下一批

性能演进见[性能优化主线](PERFORMANCE_ROADMAP.md#性能优化主线)，包含每一步的 QPS 及对应实验。

必要功能已完成，当前交付包含P2脚本缓存/连接池、P3 Ping异步及本机容量验证。没有正在进行的压测或部署；后续只按明确授权启动小批工作，不自动扩搜参数或补测旧批次。

| 事项 | 当前准确状态 | 详细记录 |
|---|---|---|
| HTTP 监控页面 | 每 2 秒通过 `/api/v1/snapshot` 一次读取总览和 Worker 明细。原采集接口保持兼容。15 项 HTTP/主动探测回归、前端渲染和 Chrome 冒烟通过，覆盖完整采集、缓存过期和恢复。本批未重测性能开销 | [接口契约](STAGE_2_HTTP_MONITOR.md#接口契约)、[验收记录](DEVELOPMENT_ISSUES.md#2026-12-03web-实时监控混用两轮采集结果) |
| 最近本机 Ping 容量 | 非阻塞客户端、12 CPU 同机共享。Redis 开启，批量入队、两道额度均为 192 时，600 并发同步起跑三轮中位 198,122 QPS。Redis 关闭的四档复核中，800 并发三轮中位 253,160 QPS | [开启复测](BALANCED_WORKER_BENCHMARK.md#redis-待处理上限提高到-192-后的并发复测)、[四档复核](BALANCED_WORKER_BENCHMARK.md#四档容量筛选与同批复核) |
| P3异步 | 固定 I/O、Submit、已准入续处理和停机取消已覆盖合法 Ping。200 并发同条件对照中，事件循环提交加回调的 QPS 中位数比业务线程提交加回调高 35.44%。事件循环提交默认关闭，协程原型已撤回 | [P3 契约](REDIS_ASYNC_PING.md)、[提交位置对照](PING_COROUTINE_TRIAL.md#补充对照事件循环提交加回调) |
| Redis 续处理优化 | 400 并发同构建三轮中位 QPS 由 181,926 提高到 193,902，P99 由 4.234 降到 4.097 ms。启用异步 Ping 后默认批量入队，开关设为 0 可回退 | [正式对照](BALANCED_WORKER_BENCHMARK.md#redis-成功回复续处理批量入队) |
| 自适应互斥锁 | 仅试线程池队列锁，1200万测量下QPS -2.37%、P95/P99 +5.84%/+5.98%，已撤回，普通锁及原O0/O2恢复 | [试验记录](ADAPTIVE_MUTEX_TRIAL.md) |
| P2a/P2b | 脚本缓存保留但重测吞吐持平；池20有本批负载+2.57%的确认，为可选值，默认10 | [脚本缓存](REDIS_SCRIPT_CACHE_OPTIMIZATION.md)、[连接池](REDIS_POOL_COMPARISON.md) |
| 线程配置 | 默认120不变；旧同步负载8线程在Redis开启有收益、关闭有回退，公共约5%目标未稳定确认；不能直接外推新异步模型 | [线程对照](THREAD_COUNT_COMPARISON.md)、[公共配置](THREAD_COMMON_CONFIGURATION.md) |

下一步候选及启动条件集中在[性能路线](PERFORMANCE_ROADMAP.md)：先区分稳定代码收益、负载端能力与CPU/Worker扩展，P4 I/O归属重构和P6百万目标尚未实施。是否继续由新需求决定；不重复已撤回的直接发送、协作流水线或自适应队列锁候选。

均衡压测使用 `--client-engine event-loop`，每个发压进程一个事件循环。早期 200 万次正式轮与四档容量复核的 240 万次正式轮分别保留。两道额度复测沿用 240 万次预算，预热为每连接 500 次。见[压测配置与结果](BALANCED_WORKER_BENCHMARK.md#redis-待处理上限提高到-192-后的并发复测)。

两道额度均提高到每 Worker 192 后，开启 Redis 的 600 并发同步起跑三轮中位 **198,122 QPS**、P99 **5.634 ms**，250 ms 错峰三轮中位 **197,971 QPS**、P99 **5.325 ms**，共 1,440 万次正式请求零失败。800 并发两种起跑方式均在预热超时，每轮发生 32 次共同额度拒绝，Redis 模块和续处理队列拒绝均为零。见[两道额度复测](BALANCED_WORKER_BENCHMARK.md#redis-待处理上限提高到-192-后的并发复测)。

默认值混合验收中，批量入队让 Ping QPS 提高 6.79%，MySQL 回源查询 P99 增加 11.72%，超过原 5% 门槛。用户随后选择在异步 Ping 下默认启用批量入队。见[混合负载验收](BALANCED_WORKER_BENCHMARK.md#批量入队默认值的混合负载验收)。

## 已交付能力

| 功能 | 范围与限制 | 契约/证据 |
|---|---|---|
| 基础快照与CLI | Master/Worker身份、连接/队列、缺失/过期/部分失败；complete不是业务健康 | [阶段1](STAGE_1_COMPLETION.md) |
| HTTP/Web与实验 | 独立Drogon、鉴权/限流/缓存、总览/Worker、真实报告导入/详情/比较及独立MySQL | [阶段2](STAGE_2_HTTP_MONITOR.md)、[阶段3](STAGE_3_WEB_EXPERIMENTS.md) |
| 事件 | 三类规则、去重/恢复/查询与页面 | [阶段4](STAGE_4_EVENTS.md) |
| 请求与资源观测 | CPU/RSS、主动Ping、逐Worker收包/handler返回/协议错误、窗口速率和三段耗时 | [资源](T7_WORKER_RESOURCES.md)、[主动探测](TCP_ACTIVE_PROBE.md)、[计数](T7_REQUEST_COUNTERS.md)、[计时](T7_REQUEST_TIMINGS.md) |
| 只读诊断 | 路由、检索/重排、八种工具、任务/报告持久化与页面；不执行Shell或自动修复 | [阶段5](STAGE_5_DIAGNOSIS.md) |
| 诊断质量 | T6案例/T8实验读取初版已交付，T11/T12工程保护与残余限制保留；停止继续打磨，不宣称广泛准确性 | [任务状态](RAG_DIAGNOSIS_TODO.md)、[T11/T12](DIAGNOSIS_EVIDENCE_POLICY.md#2026-10-28-收尾复核) |

异步模式下 queue_wait/processing 按线程池分发采样。业务线程提交时，一个成功 Ping 通常有两份分发样本；事件循环提交时只有回调续处理的一份。Redis 样本仍是一份，包含跨线程等待。Completed 只在最终 handler 返回后加一次。各阶段 P95 不能相加，客户端延迟按独立样本计算。

## 性能与运行验证边界

- O2与默认O0独立构建，保留调试符号/断言；4个服务端CPU是旧实验的taskset限制，产品并未写死4核。
- 本机有12个可用vCPU，不表示独占12个物理核。当前容量测试固定4 Worker×120线程、完整监控；不同CPU/客户端分配及Redis口径分开记录。
- 基础Ping、逐请求Redis准入和真实数据库业务不是同一负载；本批容量没有测注册/登录的业务吞吐。
- 所有本轮测试资源已清理，私有MySQL管理员SHUTDOWN后才删除目录。每批身份/端口/哈希以各自验收摘要为准，不按历史PID操作当前进程。
- 12 月实验的汇总见[均衡压测报告](BALANCED_WORKER_BENCHMARK.md)，逐轮结果在本机 `artifacts/`。早期脱敏验收摘要见对应报告或[文档导航](DOCUMENTATION_GUIDE.md)。发布状态以 Git 提交和远端分支为准。

## 历史优化与停止结论

| 批次 | 已确认结论 | 记录 |
|---|---|---|
| 监控开销 | 当批三轮中位数QPS -0.14%、P95 -0.21%，通过目标；不代替当前代码的新开销测量 | [均衡方法与验收](BALANCED_WORKER_BENCHMARK.md) |
| O2 | 当批Redis关/开吞吐+8.57%/+7.83%，保留；跨批约12%波动专项重测已取消 | [构建对照](OPTIMIZATION_BUILD_COMPARISON.md) |
| 发送空通知 | 跳过空通知取锁，保留；不等于所有共享锁竞争消失 | [发送队列](SEND_QUEUE_OPTIMIZATION.md) |
| 业务线程直接发送 | QPS回退，已撤回；不能凭减少交接次数保证收益 | [试验](SEND_INLINE_OPTIMIZATION.md)、[分析](SEND_INLINE_ANALYSIS.md) |
| 按连接拆锁 | 同批Redis关/开QPS +119.81%/+66.78%，保留专用发送/批量消费与复用保护 | [拆锁](CONNECTION_LOCK_OPTIMIZATION.md) |
| 旧协作流水线 | 开启组QPS -11.45%、P95 +20.52%，撤回；设计复核已并入历史记录 | [协作试验与复核](REDIS_PIPELINE_TRIAL.md) |

各批数字只在自己的同条件实验内解释，不相乘或拼接累计收益。旧报告、拒绝、选择门槛和历史SHA保持原版本。

## 开发收尾与停止条件

必要功能已完成；正式部署不纳入计划，展示/简历由用户负责。只处理明确新需求或影响正确性/协议/资源退出的问题，不默认增加插桩、告警、诊断优化或长压测。

保留但不自动启动：独立诊断质量评估、新案例/相似实验检索、逐线程及独立下游等待、业务探测扩展、公共线程配置、P4 I/O归属、独立压测机/Worker扩展与百万QPS口径。T11/T12残余语义问题保持已知限制，不作为收尾前置。

## 文档如何使用

README只给能力/最新数据与导航；本页给当前状态；SESSION_HANDOFF给接手步骤；PERFORMANCE_ROADMAP给性能候选及停止条件。阶段文档、DECISIONS、DEVELOPMENT_ISSUES、evaluation保留各自契约/历史证据；原始规划与upstream不覆盖当前决策。

本机默认诊断索引仍使用旧语料策略。使用当前分层语料启动诊断前，需按[阶段 5 建库说明](STAGE_5_DIAGNOSIS.md#知识与引用)重建索引。合并映射与语料审阅见[文档导航](DOCUMENTATION_GUIDE.md)。
