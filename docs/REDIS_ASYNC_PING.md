# P3 Redis固定I/O、Submit与Ping异步续处理

更新：2026-12-02。本页合并固定I/O第一步、Submit前置接口与Ping业务续处理，是P3当前实现契约入口。当前默认仍同步；异步仅接管合法无包体Ping，注册/登录/查询保持原路径。性能对照和适用条件见下文。

<a id="stream-owner"></a>

## 开关与固定I/O拥有者

同时设置 `RedisRateLimitEnable=1`、`RedisRateLimitStreamEnable=1` 和 `RedisRateLimitAsyncEnable=1` 启用异步 Ping。Stream 和 Async 默认均为 0。开启限流且设置 Async 时，缺少 Stream 会使初始化失败。关闭限流时 Async 配置不起效，也不会为 Ping 创建 Redis I/O 线程。

CRedisRateLimitStream每Worker固定一个I/O线程，独占hiredis非阻塞连接，以poll/eventfd推进持续窗口；收到一条回复即可完成一条并补发新命令，不等整批尾项。窗口最多32，Redis待处理（排队＋在途）最多192，单请求预算5秒，不等凑批。提交队列空转非空时通知eventfd；Count调用者有独立条件变量，只notify_one。NOSCRIPT只重试一次，其他不确定I/O结果不重放，部分成功保留。

只启用Stream时，业务线程调用Count同步等待。额外启用Async后才使用Submit归还业务线程。两种模式都只新增原有一个I/O线程：默认120业务线程时，每Worker总线程125→126，CPU配额不由产品改变。

开启异步 Ping 后，默认由业务线程池在分发时调用 `TryAsyncPing`。额外设置 `RedisRateLimitEventSubmitEnable=1`，改由 TCP 事件循环在收齐报文时调用，省去首次业务队列投递。该开关默认 0。设置为 1 时如果异步 Ping 未启用，Worker 初始化失败。两个入口均只接管命令 0、长度 8、CRC 为 0 的 Ping。`TryAsyncPing` 返回 true 时接管或释放缓冲区，返回 false 时沿普通业务路径处理。

每Worker仍复用原有一个Redis I/O拥有者，不新增其他线程。I/O回调只记录跨阶段Redis耗时、保存结果并投递续处理；阈值判断、异常放行、黑名单及实际_HandlePing都在业务线程完成。Completed仅在最终handler返回后累计一次。

启用异步 Ping 后，`RedisRateLimitPingBatchEnable` 默认为 1，显式设置为 0 可回退到逐条入队。每个 I/O 迭代处理完当前已到达的成功回复后，一次加锁投递最多 32 条续处理。业务线程仍逐条取出并执行。队列只接收能放下的前缀，其余任务释放资源并计入续处理拒绝。测试结果见[纯 Ping 对照](BALANCED_WORKER_BENCHMARK.md#redis-成功回复续处理批量入队)和[混合负载验收](BALANCED_WORKER_BENCHMARK.md#批量入队默认值的混合负载验收)。

<a id="submit-contract"></a>

## Count与Submit接口

CRedisRateLimitStream新增Submit(string key, Completion completion)。与Count共用固定I/O拥有者、192待处理上限、32在途窗口及5秒预算，不增加线程或修改Redis语义。

- Submit只入队，不等Redis结果；请求自持有key及回调。调用方局部string销毁/修改后仍可正确发命令。回调捕获的对象也存活到完成或取消后的回调返回。
- 空回调抛invalid_argument；容量满或停止后抛Overloaded，不调用该回调，销毁本次传入的捕获。提交成功才承诺恰好一次完成；参数传入及分配失败也不算接受。
- 已接受请求在成功、Redis错误、截止时间或Stop时执行一次回调；error非空时value无意义。NOSCRIPT仍最多重试一次，不确定断线结果不重放，部分成功保留。
- 回调在I/O拥有者线程、提交锁外执行，可能早于Submit返回。调用方必须先准备好共享状态，不能让回调引用即将返回的栈对象。
- 回调只能短暂投递/释放工作；不能调用阻塞Count、Stop或销毁stream，也不能在这里执行MySQL/业务。回调可再次Submit，但须处理停止/容量拒绝。Stop由外部生命周期拥有者调用并join，返回前回调及捕获析构已完成。
- 回调抛异常时记录callback_errors，释放本次请求，继续完成其他请求，不重试或伪装成Redis错误。业务接线须自行处理投递失败并释放消息/连接令牌；计数不保证业务成功。

同步Count保持栈Request和独立条件变量；key现在也由Request自持有。异步Request由堆分配，入队成功后交给I/O拥有者，在Finish通过RAII释放。Stop/Submit沿用同一互斥锁决定接受或拒绝，Stop后的提交不会写入已关闭eventfd。

Stats补callbacks/callback_errors；notifications仍仅表示同步notify_one次数，completions为同步通知与异步回调总数。RedisStreamStats日志同步补字段，未扩展HTTP/schema。

## 生命周期、背压与退出

- AsyncPing共同持有原消息、连接及代际、IP、结果和计时时点。在连接ioMutex下核验fd/代际并取得activeJobs；最终RAII析构释放消息、activeJobs与容量许可。Submit可能提前回调，初始调用自身也持有shared_ptr，避免返回前提前析构。
- 每Worker最多192个异步任务，许可跨越提交、Redis排队/在途、待续处理和执行，直到最终析构才归还。Redis模块的192待处理与32在途限制独立计数；不能在Redis完成时提前归还业务许可。未接管的TCP接收队列继续使用原4096条/64MiB预算。
- 续处理复用原业务队列，受相同消息数上限约束；续处理条目不重复计算消息字节，其持有的固定长度Ping已受共同额度约束。投递失败或本地容量拒绝直接丢弃并释放，不按后端故障放行，不保留无界备用队列。入队分配失败也释放队列锁并拒绝。
- 续处理前再次核验fd/代际；activeJobs阻止对象过早复用。handler与发送机制保持原保护；不新增严格同连接线序FIFO承诺，原线程池本来也不保证该顺序。
- Worker停收、停止快照后，先StopAsyncPing关闭提交门并取消/join Redis拥有者，再StopAll排空原业务队列，最后处理发送排空及连接/后端销毁。提交门与Submit受同一锁保护，不能在Stop之后再接受新的异步任务。
- 停止时在途和待续处理任务取消，不把停止取消当成Redis错误放行；已经进入handler的任务可完成。非停止的Redis异常/超时沿用原异常放行语义；NOSCRIPT重试和不确定断线不重放仍由stream负责。

`processing` 和 `queue_wait` 按每次线程池分发计时。一次成功 Ping 由业务线程提交时有两次分发，即初次提交和续处理。由 TCP 事件循环提交时只有续处理的一次分发。`redis_rate_limit` 每请求一份，从提交前计到 I/O 回调，包含跨线程等待。批量入队仍为每个续处理单独计时。客户端延迟按自身样本统计，各阶段 P95 不能相加。

## 2026-11-03 异步闭环验收

本批历史验收使用 128 个共同许可。先验证停止取消，再展开受控闭环。新增10项测试链接真实O2逻辑、线程池、连接池回收及hiredis，仅Redis对端受控；以单业务线程和扣住回复证明提交后能继续处理其他任务。覆盖：

- 正常准入及命令/Completed不重复；后端错误、超时放行；阈值拒绝。
- Redis已完成、128个续处理仍排队时，第129个任务仍被本地拒绝。
- 真实业务队列满4096条时，续处理投递失败且消息/令牌释放。
- 断线后回收线程不能提前复用；旧结果被丢弃，释放后同一连接对象可重新取得并完成新请求。
- 在途取消、已排队续处理取消，以及停止与初始提交并发。

测试同时追踪CMemory每次分配/释放，核验消息释放一次、activeJobs和许可归零。另22项stream、7项发送/复用、2项线程池计时、2项容量/退出回归通过，共43项不同测试；O0/O2构建通过。日志artifacts/redis-async-continuation-20261103/regressions.log记录最终合并结果，不重复统计预检/针对性复测。

新增测试曾有两处错误：把本地已追加命令等同于对端已读取，取消时误报1≠8；按历史地址追踪消息，使分配器将旧地址复用于发送缓冲区后误报重复释放。分别改为取消/超时下不要求对端读完、按每次分配的活动状态追踪，原产品代码未据此修改。漏测原因、同类核对和复测见[问题记录](DEVELOPMENT_ISSUES.md)。

短真实联调完成11组Redis行为（含320次并发恢复精确计数）、HTTP/原诊断工具的10→11→12份Redis样本、150ms受控延迟、异常放行及关闭空值。保存日志确认实际走回调：late-redis 353次完成/回调，阈值组5次，计时组12次；同步notifications均0，callback_errors均0。命令数可因NOSCRIPT重试多于完成，也可因连接错误少于完成，不强行相等。

私有Redis下TERM、QUIT、INT、Worker异常四种退出通过；均核验Worker回收及端口释放。测试资源及复制配置完成退出/清理核验，原MySQL未执行停止或写业务数据操作。源文件、二进制、测试结果及清理记录见[本批验收摘要](../evaluation/redis_async_ping_20261103/acceptance.json)。

## 性能证据与边界

- [4CPU三模式短对照](REDIS_ASYNC_QPS_SHORT.md)：同一O2下同步69,783、固定I/O等待68,318、异步73,752 QPS；异步相对同步+5.69%、P95 -9.38%。各模式仅一轮，不是稳定收益确认。
- [本机容量筛选与复核](PEAK_QPS_CAPACITY.md)：基础Ping在8CPU/200并发三轮中位196,622 QPS，Redis异步在12CPU共享/400并发为130,609。CPU和负载口径不同，不归因于代码优化或认为已测得绝对上限。
- [事件循环提交加回调同条件对照](PING_COROUTINE_TRIAL.md#补充对照事件循环提交加回调)：200 并发下 QPS 中位数提高 35.44%，P95 下降 20.92%。
- [批量入队同条件对照](BALANCED_WORKER_BENCHMARK.md#redis-成功回复续处理批量入队)：400 并发下 QPS 中位数提高 6.58%，P99 下降 3.24%。当时使用 128 个共同许可，600 并发补测在预热触发共同额度拒绝。
- [单独提高共同额度的复测](BALANCED_WORKER_BENCHMARK.md#共同额度提高到-192-后的并发复测)：当时 Redis 待处理上限为每 Worker 128，两档预热仍失败。
- [两道上限均为 192 的复测](BALANCED_WORKER_BENCHMARK.md#redis-待处理上限提高到-192-后的并发复测)：600 并发通过正式测量，800 并发的结果按起跑方式记录。
- [自适应锁试验](ADAPTIVE_MUTEX_TRIAL.md)：只改线程池队列锁后QPS回退2.37%，候选已撤回，当前仍是普通队列互斥锁。


## 重跑与下一步

TCP 事件循环直接提交及协程原型的历史测量见[试验记录](PING_COROUTINE_TRIAL.md)。

```bash
make -C server
make -C server OPTIMIZE=2
PYTHONPATH=testscript .venv/bin/python -m unittest test_async_ping test_redis_stream test_send_queue test_request_timings -v
.venv/bin/python testscript/test_redis_script_live.py --binary server/nginx-o2 \
  --async-ping --output /path/to/new-live-directory
PYTHONPATH=.:testscript .venv/bin/python testscript/test_redis_timing_live.py --binary server/nginx-o2 \
  --async-ping --output /path/to/new-timing-directory
```

真实联调要求6379空闲，输出目录全新；不操作已有Redis。四种退出本批复用test_shutdown.run_case，由忽略目录中带main保护的shutdown_check.py持有私有Redis，不能覆写已有输出目录重跑。

当前已交付 Ping 异步闭环、事件循环提交和批量入队。原同步、固定 I/O 等待和异步续处理三模式只有早期单轮对照。后续优先级见[当前状态](CURRENT_STATUS.md)，性能候选见[性能路线](PERFORMANCE_ROADMAP.md)。

<a id="stage1-history"></a>

## 第一层与Submit的历史验证

以下对应2026-11-03各次增量交付的当时版本，不表示当前仍缺少Submit或业务续处理；源码/二进制/文档哈希保留在各批验收JSON，不用合并后的文档重算旧哈希。

### 第一层持续补发与边界验证

11项受控RESP测试通过，链接实际hiredis：并发回复匹配、分片、NOSCRIPT一次恢复/混合只重试缺失项、单条错误隔离、非NOSCRIPT不重试、容量拒绝、截止时间、部分成功断线不重放、停止唤醒等待者并回收拥有者，以及持续补发。

持续补发测试按以下顺序控制对端，避免仅凭源码或吞吐猜测：

1. 收到请求0，暂不回复；客户端必须还能发送请求1。
2. 收到请求1后，只回复请求0，继续扣住请求1的回复。
3. 请求0调用者必须能返回并提交请求2；对端收到请求2后，才发送请求1/2的回复。

测试通过，说明第一条结果没有被尾项挡住，后续命令确实能在旧回复未全部到达时发出。截止时间检查收紧后只复测受影响2项，不重复计作新测试。

另7项原生发送/连接复用回归通过，O0/O2构建通过；真实TCP/Redis的11组缓存/限流/异常放行/重启恢复通过，HTTP/诊断计时和受控150ms延迟/关闭空值通过。私有Redis下TERM、QUIT、INT及Worker异常退出通过。

### 第一层单轮探索结果

冻结相同硬件/CPU、4 Worker、120业务线程、Redis池配置10、完整监控、200连接及每Worker49～51条、同连接预热及屏障计时。旧基线忽略私有配置中的新开关键，候选识别；源配置和二进制哈希留存。

四条件短预检8万测量/4万预热零失败，目录artifacts/redis-stream-stage1-20261102/monitor-overhead-implementation_comparison_smoke-sc_i3w3x/。随后仅Redis开启的基线/候选各一轮，每轮200万测量及10万预热，共400万测量/20万预热零失败，目录artifacts/redis-stream-stage1-20261102/exploratory-pair/。

| Redis开启，单轮 | 同步基线 | 固定I/O候选 | 变化 |
|---|---:|---:|---:|
| QPS | 72,239.555 | 73,704.149 | +2.03% |
| 客户端抽样P95 | 4.454 ms | 4.115 ms | -7.61% |
| Worker CPU合计 | 394.35% | 394.74% | 同为原4个允许CPU |
| 估算Worker CPU/请求 | 54.589 µs | 53.557 µs | 采样估计 |
| Worker峰值RSS之和 | 138.051 MiB | 124.660 MiB | 各Worker窗口峰值之和 |
| Redis进程CPU | 90.53% | 42.55% | 一轮观测 |
| 每Worker实际总线程数 | 125 | 126 | 新增1个I/O线程 |

CPU/RSS先选完全处于测量窗口的完整采样区间。**每种方案只有一轮，不是三轮中位数，也未确认稳定收益。** 不把这一轮与旧撤回试验拼接为同批改善，不据此宣称流水线正式验收或P3完成。

候选四Worker生命周期计数包含预热：共210万命令、210万完成、210万逐请求通知，最大在途32，平均追加命令组2.972，eventfd通知尝试715,904次，I/O线程CPU合计24.908秒。追加组不是网络包，notify/eventfd调用数也不是实际调度次数；CPU为拥有者生命周期数据，不冒充纯测量窗口。

### Submit前置验证

原11项RESP边界加11项Submit用例共22项通过，覆盖提交先返回、key/捕获存活、完成/取消/拒绝、回调再提交与异常、Count混用及Stop并发。该批未接TCP缓冲区，后续已由本页业务续处理实现；不能把Redis待处理128上限和跨阶段128许可混为一层。证据见[Submit批次](../evaluation/redis_stream_submit_20261103/acceptance.json)，原始目录artifacts/redis-stream-submit-20261103/。

### 第一层入口故障与资源核验

新增临时signal.py与标准库冲突，导致退出入口导入时误执行探索脚本，并使部分清理回调失败。已按保存的身份停止私有HTTP/TCP/Redis；私有MySQL原管理员SHUTDOWN完成后才删除目录，原3306实例保持。之后改名exploratory_pair.py、两入口加main保护，导入自检不创建资源；退出检查重做通过。

意外同步基线实际完成200万请求，但作为脚本失败记录单独保留在artifacts/redis-stream-stage1-20261102/aborted-import-shadow/，不纳入计划内对照。原因、此前漏测点和同类检查见[问题记录](DEVELOPMENT_ISSUES.md)。

73个测试进程身份、20个去重端口及三套私有MySQL目录核验退出/清理，包含误运行后的独立恢复；原MySQL PID 2120/start_ticks 1129及3306监听保持，复制配置确认退出后删除。原生RESP对端由各测试自身关闭并join，未混称为独立进程审计。

逐轮资源、计时、机制计数、故障恢复及源哈希见[本步摘要](../evaluation/redis_stream_stage1_20261103/acceptance.json)。源代码位于server/include/ngx_redis_stream.h、server/logic/ngx_redis_stream.cxx；受控回归入口为testscript/test_redis_stream.py。未部署、调用模型、重建索引或提交推送。

旧PID只用于历史证据，不得据此停止当前服务。真实联调要求6379空闲且输出目录全新；已有通过证据可以按版本复用，不为合并文档重新执行压测。
