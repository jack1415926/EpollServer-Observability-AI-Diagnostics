# T7 排队与线程处理耗时

实现始于2026-11-01，当前契约同步至2026-11-03。沿用WorkerSnapshotEnable，在原线程池记录耗时，接入快照、HTTP、Worker页面与原诊断工具；历史验收保持当批口径。

## 计时位置和统计

| 阶段 | 起止位置 | 样本范围 |
|---|---|---|
| queue_wait | 通过队列准入检查、持锁准备入队，到消费者出队并解锁后开始业务分发 | 成功出队、分发已返回且取得有效时钟的任务 |
| processing | 线程池一次分发开始到正常返回；普通报文调用threadRecvProcFunc，异步Ping执行初始提交或续处理 | 分发片段；同步路径含校验/准入/handler，异步两次分发之间的Redis等待不计入；提前拒绝也可形成样本 |

使用CLOCK_MONOTONIC纳秒时间，避免墙钟调整。每个排队项增加一个64位入队时刻，TCP线协议和内部消息头不变。开关在线程启动前配置；关闭时不读取计时时钟。时钟失败、起止倒序的样本进入invalid_total，单独说明覆盖缺口。

每段使用16个固定桶、独立relaxed原子累计。有限上界（微秒）为`1,5,10,25,50,100,250,500,1000,2500,5000,10000,50000,100000,1000000`，最后一桶为超过1秒。桶互斥，边界值落入对应有限桶；计时记录不新增锁或动态分配。结束计时后才更新两个直方图，统计操作位于处理区间之外；未返回的在途任务暂不入桶。两段独立采样，计时缺失或窗口边界可能使样本数不同。

线程处理样本覆盖整次业务分发，和仅统计具体处理函数返回的completed_total是不同口径。它也不同于客户端往返延迟；发送队列与网络返回尚未计入这两段。

2026-11-03新增默认关闭的[异步Ping](REDIS_ASYNC_PING.md)：processing/queue_wait仍按每次线程池分发采样，一个成功异步请求通常有提交与续处理两份样本，中间Redis等待不在processing中。redis_rate_limit覆盖提交前到I/O完成的跨线程区间，Completed仍只在最终handler返回后加一次。不能将processing降低直接解释为端到端延迟改善；历史同步版本的样本数与结果保持原口径。

## 数据契约

Worker schema_version=1新增可选request_timings对象：bucket_upper_bounds_us给出固定桶上界（最后null表示无穷），queue_wait和processing各含buckets及invalid_total。旧快照继续可读；缺失、错误类型、边界/桶数量不符及总数溢出时只将耗时标为不可用。

HTTP的workers[].timings按Worker身份返回两段统计，get_worker_metrics沿用原接口读取。

| 字段 | 含义 |
|---|---|
| status / reason | 该耗时对象的可用性及原因 |
| bucket_upper_bounds_us | 两段共用的16桶上界 |
| queue_wait / processing.buckets | 本次快照的累计桶计数 |
| sample_count_total / invalid_total | 累计有效样本数（桶之和）及计时失败数 |
| window_buckets / window_samples / window_invalid | 相邻有效快照的桶差值、有效样本量、计时失败量 |
| interval_ms | 该统计窗口的Worker快照BOOTTIME时间差 |
| p50_upper_bound_us / p95_upper_bound_us | 对窗口桶差值按nearest-rank计算的分位数所在桶上界，单位微秒 |
| p95_overflow / overflow_samples | P95是否落在无穷桶，以及窗口中超过1秒的样本数 |

首次及基线重建时窗口值为null；同一份快照重复读取复用上次窗口。无有效样本时window_samples=0、分位数为null；P95落在无穷桶时上界为null且p95_overflow=true，页面显示“> 1,000 ms”。计时失败量随窗口单独展示。

基线绑定boot ID、Master/Worker PID及启动刻度、采样时间和序号。桶/计时失败计数回退、时间/序号异常时重建；缺失、过期、非法字段、身份或名单失败及成员移除清除基线。缺失值保持null。

页面分别显示两段P95上界、有效样本n和窗口长度。显示“≤ 0.1 ms”表示该窗口P95所在桶上界为100微秒，并非精确P95。原请求计数和资源观测分别保留。

## 验证入口

```bash
make -C server
make -C monitor
make -C monitor http
PYTHONPATH=testscript python3 -m unittest test_request_timings test_metrics_collector -v
.venv/bin/python testscript/test_request_counters_live.py --timings --output /absolute/path/to/new-directory
node testscript/test_diagnosis_render.js
```

最小真实线程池验证包含两种工况：阻塞首任务并积压100份任务后放行，以及串行发送、每份处理2ms。验证桶边界、时钟失效、开关关闭、样本数量和原线程池排空行为。原始桶分布位于artifacts/request-timings-20261101/controlled-pool.json。

## 本批验证记录

49项发布/采集/HTTP、原子计数、线程池及队列容量回归通过；包括旧格式、非法桶、窗口分位数、空窗口、无穷桶、重复样本、回退、过期和身份/名单变化。49项诊断/语料回归通过，验证原工具读取以及“桶上界+样本数”的观测回答。JS语法及渲染回归通过。

复核发现初版处理区间包含一次排队直方图更新，已将两段统计更新移到结束计时后。随后仅重测受影响的两项线程池用例与真实TCP，原初版目录和对应线程池源码摘要保留。最终受控工况分布位于`artifacts/request-timings-20261101/controlled-pool-final.json`：

| 工况 | 每段样本数 | 排队P95桶上界 | 线程处理P95桶上界 |
|---|---:|---:|---:|
| 阻塞首任务约120ms，积压100份后放行 | 101 | 1,000,000µs | 1µs |
| 串行发送，每份处理睡眠2ms | 50 | 250µs | 5,000µs |

第一种工况的多数任务耗在排队；首任务的长处理占比很小，仍保留在原始桶中。第二种工况没有持续积压，处理分布更高。这组结果展示两段统计的区分作用，分位数均按固定桶上界解释。

最终真实TCP证据为`artifacts/request-timings-final-20261101/`。48条连接各25次Ping，两段在同一1001ms窗口内各取得1200份有效样本，计时失败均为0；排队P95桶上界250µs、线程处理P95桶上界1000µs。含此前错误报文的累计计时样本各1219，处理函数返回累计数为1215，符合分发样本与具体handler计数的口径差异。

暂停Worker后统计不可用且数值为null，恢复后的第一份快照重新预热；新Worker从零开始。原get_worker_metrics经真实HTTP返回同一份累计桶数据。TERM、QUIT、INT与Worker崩溃四种退出路径通过。

页面独立回放该真实HTTP窗口，验证P95上界及n=1200、390px窄屏、键盘横滚与断开清空；页面宽度和文档宽度均为390px。axe扫描0违规、1项对比度待人工核对，沿用既有表格样式并结合截图检查。临时TCP/HTTP、页面夹具和浏览器已退出，相关端口释放、临时配置删除；原MySQL及本机nginx.conf保持。脱敏结果及来源哈希见[验收摘要](../evaluation/request_timings_20261101/acceptance.json)。

本批完成分阶段计时功能验证；新增插桩开销按后续同口径对照量化，既有性能结果保留原版本。

## 当前Redis计时边界

同步路径记录RedisRateLimitCount（EVALSHA及必要脚本恢复）或Count的客户端调用开始到返回/抛异常，包含池等待、通信和Redis执行，是本次processing的一部分。异步Ping记录提交前到I/O完成的跨线程区间，覆盖等待；结果回业务队列后的等待/handler不在该Redis区间，中间Redis等待也不在processing内。本地容量拒绝不冒充后端错误或成功样本。

redis_rate_limit是聚合客户端区间，不等于Redis服务端内部耗时，不区分成功与异常样本。沿用WorkerSnapshotEnable及RedisRateLimitEnable；关闭为disabled、旧版缺失为unsupported、字段非法为invalid_timings，数值为null，仅重建该阶段基线，不破坏原排队/处理统计。各阶段P95不能相加或相减，也不能由异步processing缩短推断端到端变快。

以下2026-11-01的eval()描述和验收属于当时同步实现；当前调用与异步寿命以本节及[Redis异步契约](REDIS_ASYNC_PING.md)为准。

## Redis限流客户端调用耗时（2026-11-01增量）

按用户新增要求，只补充原线程分发内Redis限流eval()调用的耗时，不展开其他环节。Worker快照的request_timings新增可选redis_rate_limit，包含enabled、16个互斥buckets及invalid_total；HTTP和原get_worker_metrics工具在workers[].timings.redis_rate_limit返回累计/窗口样本数、计时缺失数及P50/P95桶上界，复用原统计字段。

计时从调用eval()前到正常返回或异常抛出，包含redis-plus-plus连接池等待、通信、Redis执行和客户端结果处理；不等同Redis服务端执行耗时，也不是独立的池等待指标。Lua脚本文本和key字符串构造、阈值判断、异常日志及其他业务Redis缓存操作不在此区间；调用表达式内的参数转换计入。作用域析构保证异常调用同样入桶，保留既有限流、阈值及异常降级放行行为；不区分成功与异常耗时样本。它是processing的一部分，不能将两者相加；不同阶段的P95不能相加或相减推算剩余耗时。

计时沿用WorkerSnapshotEnable，且只在RedisRateLimitEnable开启时记录；快照关闭时不读取本区间时钟，限流关闭时不执行eval()且不产生样本。HTTP对enabled=false返回reason=disabled、统计数值为null；旧快照缺少该阶段为unsupported，非法新阶段为invalid_timings，仅该阶段不可用，原排队/处理统计继续有效。

新阶段独立建立窗口基线。首次启用、缺失/非法后恢复及身份变化重新预热，回退时当前窗口为空；样本过期时全部阶段失效。重复读取复用同一窗口，空窗口有效样本数为0、分位数为null。页面新增“Redis限流调用P95”，与排队、线程处理并排显示桶上界、n及窗口，区分未启用、旧版未提供和无有效样本。

## Redis计时增量验收

复现入口：

```bash
make -C server
make -C monitor
make -C monitor http
PYTHONPATH=testscript python3 -m unittest test_request_timings test_metrics_collector test_worker_snapshot test_http_monitor -v
PYTHONPATH=.:testscript .venv/bin/python testscript/test_redis_timing_live.py --output /absolute/path/to/new-directory
node testscript/test_diagnosis_render.js
```

真实联调入口要求6379空闲，创建归属明确的私有Redis及TCP/HTTP，沿用现有业务MySQL连接配置；不写业务数据。正常10次Ping对应10份Redis样本，CLIENT PAUSE 150ms后的第11次产生超过100ms样本；停止私有Redis后第12次Ping沿用异常放行并产生第12份计时。另启关闭限流的Worker，10次Ping通过、Redis统计为空；HTTP及原诊断工具核对通过。TCP/HTTP/Redis均确认退出、端口释放后删除临时TCP配置，原始证据保留于artifacts/redis-timing-live-20261101/。

本批不新增事件、自动诊断、数据库等待、发送计时或新工具，不重新量化QPS及插桩开销；10月31日成绩保留原版本。完成这个单区间增量后继续保持开发收尾边界。

本增量实际验证：48项底层/采集/HTTP回归通过（36项本地、12项HTTP在沙箱外补验），50项诊断/语料回归通过；TCP、CLI、HTTP构建通过，JS语法及生产渲染用例通过。TERM、QUIT、INT和Worker异常退出四场景确认回收与端口释放。页面沿用既有横向滚动表格，本次以生产JS渲染回归核对新增列和空值状态，未重跑浏览器或付费模型。脱敏数据与来源哈希见[本批验收记录](../evaluation/redis_rate_limit_timing_20261101/acceptance.json)。
