# T7 排队与线程处理耗时

2026-11-01。沿用WorkerSnapshotEnable，在原线程池记录两段服务端耗时，接入快照、HTTP、Worker页面与原诊断工具。

## 计时位置和统计

| 阶段 | 起止位置 | 样本范围 |
|---|---|---|
| queue_wait | 通过队列准入检查、持锁准备入队，到消费者出队并解锁后开始业务分发 | 成功出队、分发已返回且取得有效时钟的任务 |
| processing | 调用threadRecvProcFunc前，到该调用正常返回 | 整个线程分发过程，含CRC/身份校验、Redis限流及具体处理函数；提前拒绝也可形成样本 |

使用CLOCK_MONOTONIC纳秒时间，避免墙钟调整。每个排队项增加一个64位入队时刻，TCP线协议和内部消息头不变。开关在线程启动前配置；关闭时不读取计时时钟。时钟失败、起止倒序的样本进入invalid_total，单独说明覆盖缺口。

每段使用16个固定桶、独立relaxed原子累计。有限上界（微秒）为`1,5,10,25,50,100,250,500,1000,2500,5000,10000,50000,100000,1000000`，最后一桶为超过1秒。桶互斥，边界值落入对应有限桶；计时记录不新增锁或动态分配。结束计时后才更新两个直方图，统计操作位于处理区间之外；未返回的在途任务暂不入桶。两段独立采样，计时缺失或窗口边界可能使样本数不同。

线程处理样本覆盖整次业务分发，和仅统计具体处理函数返回的completed_total是不同口径。它也不同于客户端往返延迟；发送队列与网络返回尚未计入这两段。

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
