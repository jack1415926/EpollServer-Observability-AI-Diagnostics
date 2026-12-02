# EpollServer Observability & AI Diagnostics

Linux C++ TCP服务的可观测性与只读辅助诊断项目：保留自定义TCP协议和业务，以独立Drogon提供监控/Web，再接入事件、实验持久化与Python RAG诊断。

项目用于工程能力验证；必要功能已完成，后续优化按明确需求小批推进，正式部署不纳入计划。

## 当前状态

统一进度与保留待办见[CURRENT_STATUS](docs/CURRENT_STATUS.md)，新会话先读[SESSION_HANDOFF](docs/SESSION_HANDOFF.md)。[文档导航与合并映射](docs/DOCUMENTATION_GUIDE.md)区分当前契约、实验记录和历史材料，旧阶段的“下一步”不覆盖当前状态。

当前保留O2独立构建、按连接拆锁、Redis脚本缓存/可选池大小和默认关闭的[Ping固定I/O＋异步准入](docs/REDIS_ASYNC_PING.md)。业务线程直接发送、协作流水线、自适应队列锁三个未达门槛候选均已撤回。

近期容量测试使用非阻塞压测客户端、O2、4 Worker、每 Worker 120 个业务线程、完整监控和 12 个逻辑 CPU 同机共享。两种 Redis 模式的记录来自各自批次。

- Redis 限流开启，事件循环提交、批量入队，两道额度均为每 Worker 192。600 并发同步起跑三轮中位 **198,122 QPS**、P99 5.634 ms，两种起跑方式合计 1,440 万次正式请求零失败。800 并发在预热触发共同额度拒绝。详见[两道额度复测](docs/BALANCED_WORKER_BENCHMARK.md#redis-待处理上限提高到-192-后的并发复测)。
- Redis 限流关闭，基础 Ping，800 并发三轮中位 **253,160 QPS**、P99 7.723 ms，最高单轮 **258,613 QPS**。同批 400 并发中位为 233,796 QPS、P99 4.366 ms。详见[四档容量筛选与同批复核](docs/BALANCED_WORKER_BENCHMARK.md#四档容量筛选与同批复核)。

启用异步 Ping 后，成功回复的续处理默认批量入队，可设置 `RedisRateLimitPingBatchEnable=0` 回退。400 并发纯 Ping 同构建对照中，QPS 提高 **6.58%** 至 **193,902**。混合负载下 Ping 吞吐为 **169,019 → 180,490 QPS**，MySQL 回源查询 P99 增加 **11.72%**。详见[性能优化主线](docs/PERFORMANCE_ROADMAP.md#性能优化主线)和[混合负载对照](docs/BALANCED_WORKER_BENCHMARK.md#批量入队默认值的混合负载验收)。

## 已交付能力

| 能力 | 范围 |
|---|---|
| TCP快照与HTTP | Master/Worker身份、连接/队列、缺失/过期/部分失败，独立CLI与鉴权/限流/缓存接口 |
| Web、实验与事件 | 同一份快照刷新实时总览和 Worker 明细，真实报告导入/详情/比较，独立MySQL持久化，三类事件规则及恢复 |
| 业务观测 | CPU/RSS、主动TCP Ping、请求计数/速率、排队/线程分发/Redis耗时直方图 |
| 只读诊断 | 路由、混合检索/重排、八种只读工具、异步任务/报告及页面；不执行Shell或自动修复 |

T6案例及T8实验读取已有初版。T11/T12工程保护已交付，语义/生成限制仍保留，已决定停止继续打磨；没有广泛独立诊断准确性声明。详细边界见[当前状态](docs/CURRENT_STATUS.md)和[诊断任务记录](docs/RAG_DIAGNOSIS_TODO.md)。

## 从哪里开始

1. 阅读[AGENTS.md](AGENTS.md)、[实施决策](docs/DECISIONS.md)和[开发流程](docs/DEVELOPMENT_WORKFLOW.md)；问题/修复见[DEVELOPMENT_ISSUES](docs/DEVELOPMENT_ISSUES.md)。
2. 当前实现查[文档导航](docs/DOCUMENTATION_GUIDE.md)；性能候选和停止条件查[PERFORMANCE_ROADMAP](docs/PERFORMANCE_ROADMAP.md)。
3. 历史源码来源见[SOURCE_BASELINE](docs/SOURCE_BASELINE.json)，最初需求见[原始规划](docs/PROJECT_PLAN_V1.0_ORIGINAL.md)；发生冲突时以已确认决策和当前需求为准。

```bash
git clone https://github.com/jack1415926/EpollServer-Observability-AI-Diagnostics.git epoll-observability
cd epoll-observability
make -C server                 # 默认O0，server/nginx
make -C server OPTIMIZE=2      # 独立O2，server/nginx-o2
make -C monitor               # 指标CLI
make -C monitor http          # Drogon HTTP/Web
```

TCP依赖Linux、G++ C++17、Make、pthread、MySQL client、hiredis和redis-plus-plus。配置好MySQL/Redis后，从配置目录执行`./nginx`或`./nginx-o2`；nginx.conf按当前工作目录读取。拉取更新前保留本地修改，不用reset清理工作树。

## 已确认的边界

- TCP保留原协议及注册/登录/查询；HTTP承担监控、实验和诊断入口。Worker意外退出仍触发整个TCP服务退出，不自动补起。
- Redis 池默认 10。固定 I/O、异步 Ping 和事件循环提交需显式启用。异步 Ping 启用后默认批量入队，仅接管合法无包体 Ping，其他业务沿原路径。
- 指标缺失保留null；快照complete不等于TCP业务健康，历史测量不冒充当前实测，不同CPU/负载的数字不作代码因果结论。
- 测试进程确认退出后才删除数据目录，私有MySQL优先管理员SHUTDOWN；保护原服务、凭据及业务数据。
- 本机server/nginx.conf、凭据、.deps/、artifacts/、二进制和原始日志不纳入本次交付。当前认证仍有明文密码和注册响应回传密码的问题，仅用于隔离开发环境，公开部署前另行处理。

## 目录

| 路径 | 内容 |
|---|---|
| server/、sql/ | TCP服务与数据库初始化材料 |
| monitor/ | 快照CLI、独立Drogon HTTP/Web及事件/实验接口 |
| diagnosis/ | Python只读RAG/Agent、任务服务、知识与依赖说明 |
| testscript/ | 协议、集成、生命周期、均衡压测和离线分析 |
| docs/、evaluation/ | 契约/历史记录及脱敏验收摘要 |
| epoll_mcp/ | 保留的旧只读stdio入口 |
| docs/upstream/、sources/ | 上游文档快照/本地参考克隆；sources不提交，也不是构建依赖 |

项目远端为[jack1415926/EpollServer-Observability-AI-Diagnostics](https://github.com/jack1415926/EpollServer-Observability-AI-Diagnostics)。当前默认使用受审阅的分层语料，catalog/legacy通过显式入口访问；历史整合选择见[main合并记录](docs/MAIN_MERGE_2026-10-29.md)。文档变化后旧索引不能直接视为当前版本，索引重建和远端模型调用须独立安排。
