# 新会话接续说明

更新：2026-12-02。当前进度以[CURRENT_STATUS](CURRENT_STATUS.md)为准，设计以[DECISIONS](DECISIONS.md)与新用户要求为准。本页只列接手步骤，不重复实验报告或把历史“下一步”当作当前任务。

## 阅读顺序

1. 根目录AGENTS.md、README、[开发流程](DEVELOPMENT_WORKFLOW.md)与[当前状态](CURRENT_STATUS.md)。
2. [P3统一契约](REDIS_ASYNC_PING.md)：固定I/O、Count/Submit、消息/activeJobs、共同预算、续处理/停止及第一层历史证据。
3. [当前容量和预热边界](BALANCED_WORKER_BENCHMARK.md#四档容量筛选与同批复核)、[批量入队对照](BALANCED_WORKER_BENCHMARK.md#redis-成功回复续处理批量入队)、[性能路线](PERFORMANCE_ROADMAP.md)。
4. 准备联调或处理故障时读[问题记录](DEVELOPMENT_ISSUES.md)；合并前旧文件名查[文档映射](DOCUMENTATION_GUIDE.md)。

## 当前必须知道的状态

- 必要功能链路已交付，无正式部署计划。诊断T11/T12残余优化已停止，不能重新列为收尾前置。
- P2a脚本缓存、可选Redis池大小和P3 Ping异步都已实现；默认池10、Stream/Async关闭，其他业务保持原路径。
- 两个试验开关都启用时，只有合法无包体Ping提交后返回，结果交回原业务线程池。128许可覆盖至最终处理/取消，StopAsyncPing必须早于StopAll；不要重新引入栈/裸消息回调或二次准入。
- 自适应队列锁候选已撤回，当前线程池仍普通锁；直接发送、旧协作流水线同样已撤回，不重复试验或自动调参数。
- 事件循环提交加回调作为默认关闭的选项保留，Ping 协程原型撤回，TCP 仍用 C++17。均衡压测以 `--client-engine event-loop` 启用非阻塞客户端，旧线程模式保留。
- 四档容量复核报告 Redis 开启 400 并发为 181,122 QPS，Redis 关闭 800 并发为 253,160 QPS。独立的批量入队同构建对照中，400 并发从 181,926 提高到 193,902 QPS，P99 从 4.234 降到 4.097 ms。启用异步 Ping 后默认批量入队，可用 `RedisRateLimitPingBatchEnable=0` 回退。
- 默认批量入队复测中，600 和 800 并发仍因每 Worker 的 128 个异步 Ping 共同额度饱和而在预热超时。混合负载和拒绝计数见[当前状态](CURRENT_STATUS.md#当前结论与下一批)。

## 证据与复用

当前功能、历史第一层/Submit、短对照、锁试验和容量结果均有独立evaluation摘要，入口见对应文档。已有通过结果按版本复用，不因换会话重跑压测、浏览器或模型。

最新原始记录在 `artifacts/redis-ping-ramp/`、`artifacts/redis-ping-delivery/`、`artifacts/redis-ping-batch/` 和 `artifacts/event-client-capacity-grid/`。私有源配置已清理，重跑使用新目录和权限 600 的私有配置，先确认资源生命周期与真实样例。

## 工作树与交付

本轮代码、测试、文档和脱敏摘要统一整理提交；具体已发布版本以git log及远端分支核对，不硬编码某个旧HEAD。接手先看git status和diff，保留用户新增修改，不reset/checkout清空工作树。

server/nginx.conf是必须留在本地的既有修改；凭据、.deps/、artifacts/、原始日志和二进制不提交。所有本轮测试实例已退出，仍须核验当下进程/端口归属，不凭旧PID终止服务。

没有默认自动开始的下一阶段。若用户继续性能工作，先冻结一个具体问题、对照与停止条件，再选负载端能力、线程配置、同条件收益确认或P4/P5的最小增量；不同时改多个因素。
